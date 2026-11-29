"""Regression coverage for interrupted experiments and sealed session results."""
import copy
from concurrent.futures import ThreadPoolExecutor

import pytest

from iatest.evaluation.contracts import digest
from iatest.evaluation.storage import EvaluationStore, read_json
from iatest.evaluation.runtime_contracts import validate_runtime
from iatest.evaluation.workload import workload_report
from iatest.evaluation.workload_reports import revise_workload_resources
from test_evaluation_gap_fixes import synthetic_load


def experiment(root, *, trials=1):
    from test_evaluation_delivery import reference_assets
    from test_evaluation_semantic import Model
    from iatest.evaluation.service import run_suite
    from iatest.evaluation.semantic import judge_run
    store, suite, rubric = reference_assets(root)
    suite.update(version='experiment-recovery', trials=trials, judge={'mode': 'advisory', 'rubric': rubric})
    store.import_asset('suite', suite)
    baseline = run_suite(root, 'demo', 'assets/agent/suites/answer.json')
    Model.corrupt = False
    judge_run(root, 'demo', baseline.run_id, gateway_factory=Model)
    manifest = read_json(store.run_directory(baseline.run_id) / 'manifest.json')
    store.import_asset('experiment', {'schema_version': 1, 'id': 'recovery', 'version': '1', 'baseline_run_id': baseline.run_id, 'baseline_manifest_sha256': manifest['sha256'], 'baseline_grade_revision': 2, 'suite_ref': 'assets/agent/suites/answer.json'})
    return store


def test_experiment_judge_interruption_reuses_persisted_candidate(tmp_path, monkeypatch):
    from iatest.evaluation.experiments import run_experiment
    from test_evaluation_semantic import Model
    from iatest.evaluation import semantic
    store = experiment(tmp_path)
    actual_judge = semantic.judge_run
    monkeypatch.setattr(semantic, 'judge_run', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('judge worker interrupted')))
    with pytest.raises(ValueError, match='reuse this run'):
        run_experiment(tmp_path, 'demo', 'assets/agent/experiments/recovery.json')
    pending = store.ledger.get('experiment_pending', 'recovery')
    candidate = pending['candidate_run_id']
    assert (store.run_directory(candidate) / 'report.json').exists()
    monkeypatch.setattr('iatest.evaluation.experiments.run_suite', lambda *a, **k: pytest.fail('Target must not run twice'))
    monkeypatch.setattr(semantic, 'judge_run', actual_judge)
    result = run_experiment(tmp_path, 'demo', 'assets/agent/experiments/recovery.json', gateway_factory=Model)
    assert result['run_id'] == candidate and result['compatible']
    assert store.ledger.get('experiment_pending', 'recovery')['state'] == 'completed'
    assert store.ledger.permits() == []


def test_experiment_dispatch_crash_keeps_identity_and_refuses_replay(tmp_path, monkeypatch):
    from iatest.evaluation.experiments import run_experiment
    store = experiment(tmp_path)
    calls = []
    def interrupted(*args, **kwargs):
        calls.append(kwargs['run_id'])
        raise RuntimeError('process disappeared before a report was sealed')
    monkeypatch.setattr('iatest.evaluation.experiments.run_suite', interrupted)
    with pytest.raises(RuntimeError): run_experiment(tmp_path, 'demo', 'assets/agent/experiments/recovery.json')
    pending = store.ledger.get('experiment_pending', 'recovery')
    with pytest.raises(ValueError, match='recover-run'): run_experiment(tmp_path, 'demo', 'assets/agent/experiments/recovery.json')
    assert calls == [pending['candidate_run_id']]


def test_judge_retry_only_fills_missing_explicit_revisions(tmp_path):
    from iatest.evaluation.semantic import judge_run, append_revision
    from iatest.evaluation.service import run_suite
    from test_evaluation_semantic import Model
    store = experiment(tmp_path, trials=2)
    candidate = run_suite(tmp_path, 'demo', 'assets/agent/suites/answer.json')
    report = read_json(store.run_directory(candidate.run_id) / 'report.json')
    first = report['trials'][0]
    append_revision(store, first['trial_id'], first, first, actor='human', reason='Existing explicit revision')
    before = (store.run_directory(candidate.run_id) / 'trials' / first['trial_id'] / 'revisions/2.json').read_bytes()
    result = judge_run(tmp_path, 'demo', candidate.run_id, gateway_factory=Model, revision='2')
    assert result['selected'] == 1
    assert (store.run_directory(candidate.run_id) / 'trials' / first['trial_id'] / 'revisions/2.json').read_bytes() == before
    assert not list(store.run_directory(candidate.run_id).glob('trials/*/revisions/3.json'))


@pytest.mark.parametrize('lifecycle', ['completed', 'cancelled', 'timed_out', 'error'])
def test_workload_resource_revisions_preserve_original_and_canonical_gate(tmp_path, lifecycle):
    store, directory = synthetic_load(tmp_path, created=1, passed=1, planned=1)
    state = store.ledger.get('workloads', 'workload-test')
    state['lifecycle'] = lifecycle
    store.ledger.put('workloads', 'workload-test', state)
    store.ledger.reserve_permit('pending', 'workload-test', {})
    original = workload_report(store, 'workload-test')
    original_bytes = (directory / 'report.json').read_bytes()
    result_bytes = (directory / 'result.json').read_bytes()
    store.ledger.release_permit('pending', confirmed=True)
    assert workload_report(store, 'workload-test') == original
    revised = revise_workload_resources(store, 'workload-test', actor='reviewer', reason='Confirmed remote stopped')
    assert revised['pending_remote'] == 0 and revised['report_revision'] == 2
    assert revised['gate_verdict'] == ('passed' if lifecycle == 'completed' else 'inconclusive')
    assert workload_report(store, 'workload-test', revision='2') == revised
    assert workload_report(store, 'workload-test', revision='latest') == revised
    assert (directory / 'report.json').read_bytes() == original_bytes
    assert (directory / 'result.json').read_bytes() == result_bytes
    record = read_json(directory / 'resource-revisions/2.json')
    validate_runtime('workload_resource_revision', record)
    assert record['operation']['gate_verdict'] == revised['gate_verdict']
    assert record['operation']['workload_summary']['report_sha256'] == digest(revised)
    assert revise_workload_resources(store, 'workload-test') == revised
    assert len(list((directory / 'resource-revisions').glob('*.json'))) == 1


def test_simultaneous_resource_revisions_are_idempotent(tmp_path):
    store, directory = synthetic_load(tmp_path, created=1, passed=1, planned=1)
    store.ledger.reserve_permit('pending', 'workload-test', {})
    workload_report(store, 'workload-test')
    store.ledger.release_permit('pending', confirmed=True)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: revise_workload_resources(store, 'workload-test'), range(2)))
    assert results[0] == results[1]
    assert len(list((directory / 'resource-revisions').glob('*.json'))) == 1


def test_partial_cohort_preserves_known_counts_but_no_global_point():
    from iatest.evaluation.cohorts import cohort_counts
    from iatest.evaluation.scope_metrics import evaluate_scope, task_results
    samples = [{'quality_verdict': 'passed', 'remote_status': 'completed'}]
    facts = {'cohort': cohort_counts(samples, 2), 'duration_seconds': 1, 'complete': False}
    row = evaluate_scope('session', facts, selected=['cohort_success_rate'], dependencies={'task_success': task_results(samples)})[0]
    assert (row['planned'], row['assessed'], row['unknown']) == (2, 1, 1)
    assert (row['lower'], row['upper'], row['raw_value']) == (.5, 1, None)
    facts['denominator_known'] = False
    row = evaluate_scope('session', facts, selected=['cohort_success_rate'], dependencies={'task_success': task_results(samples)})[0]
    assert row['lower'] is row['upper'] is row['raw_value'] is None
    assert row['details']['denominator_status'] == 'observed_subset_only'


@pytest.mark.parametrize('change', [
    {'status': 'paased'}, {'required': 1}, {'unexpected': True},
    {'evidence_authorities': ['invented']}, {'assertions': [{'id': 'a', 'status': 'paased', 'weight': 1}]},
])
def test_trial_check_contract_rejects_nested_invalid_fields(change):
    check = {'id': 'fact', 'type': 'output_assertion', 'dimension': 'answer', 'weight': 1, 'required': True, 'hard': True, 'status': 'passed', 'evidence_authorities': ['framework_observed'], 'evidence_refs': []}
    row = {'run_id': 'run', 'trial_id': 'trial', 'case_id': 'case', 'execution': {'status': 'completed'}, 'quality_verdict': 'passed', 'gate_verdict': 'passed', 'checks': [check], 'metrics': {}, 'resource_status': 'released', 'grade_revision': 1}
    validate_runtime('trial_result', row)
    check.update(change)
    with pytest.raises(ValueError): validate_runtime('trial_result', row)


def test_operation_failed_overwrite_does_not_corrupt_index(tmp_path):
    store = EvaluationStore(tmp_path, 'demo')
    key = store.operation('test', {})
    sealed = store.save_operation(key, {'lifecycle': 'completed', 'state': 'good'})
    with pytest.raises(ValueError, match='immutable'):
        store.save_operation(key, {'lifecycle': 'completed', 'state': 'changed'})
    assert store.ledger.get('operations', key) == sealed
    assert store.save_operation(key, {'lifecycle': 'completed', 'state': 'good'}) == sealed
    assert store.operation('test', {}, operation_id=key) == key
    assert store.ledger.get('operations', key) == sealed
    with pytest.raises(ValueError, match='different inputs'):
        store.operation('test', {'changed': True}, operation_id=key)


def test_workload_judge_backlog_stops_admission_and_keeps_selected_trials(tmp_path):
    from examples.evaluation.reference_agent import ProtocolReferenceAgent
    from test_agent_evaluation import assets
    from iatest.evaluation.workload import run_workload
    with ProtocolReferenceAgent() as agent:
        store = assets(tmp_path, agent.url)
        spec = store.get('workload', 'order-arrival-v1')
        spec.update(version='bounded-judges', phases=[{'id': 'measure', 'duration_seconds': 2, 'measurement': True, 'tasks_per_second': 10}], max_inflight_remote=1)
        spec['chunk']['max_trials'] = 1
        spec['trial_budget']['timeout_ms'] = 3000
        spec['session_budget'].update(timeout_seconds=10, max_trials=50, max_http_requests=1000)
        spec['judging'] = {'mode': 'advisory', 'sample_rate': 1, 'max_pending_trials': 2, 'budget': {'timeout_seconds': 10, 'max_model_calls': 20, 'max_tokens': 100000}}
        store.import_asset('workload', spec)
        report = run_workload(tmp_path, 'demo', 'assets/agent/workloads/order-arrival-v1.json')
        assert report['stop_reason'] == 'judge_backlog_exhausted'
        assert report['trials_created'] == report['judge_backlog'] == 2
        assert report['harness_saturation']['owner'] == 'harness'
        assert report['gate_verdict'] == 'inconclusive'
        assert sum(j['pending_trials'] for j in store.ledger.list('judge_jobs')) == 2
        assert store.ledger.permits() == []


def test_progress_is_not_a_final_report_and_seal_recovers_missing_operation(tmp_path):
    store, directory = synthetic_load(tmp_path, created=1, passed=1, planned=1)
    state = store.ledger.get('workloads', 'workload-test')
    state['lifecycle'] = 'paused'
    store.ledger.put('workloads', 'workload-test', state)
    progress = workload_report(store, 'workload-test')
    assert progress['lifecycle'] == 'paused' and (directory / 'progress.json').exists()
    assert not (directory / 'report.json').exists()
    state['lifecycle'] = 'completed'
    store.ledger.put('workloads', 'workload-test', state)
    from iatest.evaluation.workload_reports import save_workload_operation
    from unittest.mock import patch
    with patch('iatest.evaluation.workload_reports.save_workload_operation', side_effect=OSError('index unavailable')):
        with pytest.raises(OSError): workload_report(store, 'workload-test')
    sealed_bytes = (directory / 'report.json').read_bytes()
    recovered = workload_report(store, 'workload-test')
    assert recovered['gate_verdict'] == 'passed'
    assert (directory / 'report.json').read_bytes() == sealed_bytes
    assert read_json(directory / 'result.json')['workload_summary']['report_sha256'] == digest(recovered)


def test_resource_revision_rejects_tampering(tmp_path):
    from iatest.evaluation.storage import write_json
    store, directory = synthetic_load(tmp_path, created=1, passed=1, planned=1)
    store.ledger.reserve_permit('pending', 'workload-test', {})
    workload_report(store, 'workload-test')
    store.ledger.release_permit('pending', confirmed=True)
    revise_workload_resources(store, 'workload-test')
    path = directory / 'resource-revisions/2.json'
    record = read_json(path)
    record['report']['gate_verdict'] = 'failed'
    write_json(path, record)
    with pytest.raises(ValueError, match='canonical operation'):
        workload_report(store, 'workload-test', revision='latest')


def test_root_agent_cannot_release_while_delegate_resources_are_unknown(tmp_path, monkeypatch):
    from test_evaluation_delivery import reference_assets
    from iatest.evaluation.service import run_suite
    from iatest.evaluation.stdio import StdioAgent
    from iatest.evaluation.recovery import reconcile
    store, _, _ = reference_assets(tmp_path)
    start = StdioAgent.start
    def with_child(self, request):
        snapshot = start(self, request)
        root = store.ledger.get('slots', request['trial_id'])
        store.ledger.reserve_permit('child-pending', root['run_id'], {'parent_trial_id': request['trial_id']})
        return snapshot
    monkeypatch.setattr(StdioAgent, 'start', with_child)
    result = run_suite(tmp_path, 'demo', 'assets/agent/suites/answer.json')
    row = read_json(store.run_directory(result.run_id) / 'report.json')['trials'][0]
    assert row['quality_verdict'] == 'passed' and row['gate_verdict'] == 'inconclusive'
    assert row['resource_status'] == 'pending_reconciliation'
    assert result.verdict == 'inconclusive' and len(store.ledger.permits()) == 2
    assert reconcile(tmp_path, 'demo', row['trial_id'])['resource_status'] == 'pending_reconciliation'
    store.ledger.release_permit('child-pending', confirmed=True)
    assert reconcile(tmp_path, 'demo', row['trial_id'])['resource_status'] == 'released'
    assert store.ledger.permits() == []


@pytest.mark.parametrize('field,value', [
    ('messages', [{'role': 'assistant', 'content': 'x', 'authority': 'target_reported', 'unexpected': True}]),
    ('messages', [{'role': 'invented', 'content': 'x', 'authority': 'target_reported'}]),
    ('timing', {'agent_e2e_ms': 'fast'}), ('timing', {'phases': {'cleanup_ms': -1}}),
    ('handoffs', [{'handoff_id': 'h', 'correlation_id': 'c', 'recipient': 'r', 'status': 'invented'}]),
])
def test_canonical_trace_rejects_malformed_nested_contracts(field, value):
    from iatest.evaluation.traces import normalize
    trace = normalize({'output': {'text': 'ok'}}, run_id='run', trial_id='trial')
    trace[field] = value
    with pytest.raises(ValueError): validate_runtime('canonical_trace', trace)


def test_breaking_update_cannot_pass_controls_that_never_measure_changed_metric(tmp_path):
    from test_evaluation_delivery import reference_assets
    from test_evaluation_gap_fixes import fixed_regression
    from test_agent_evaluation_operations import Sources, TemplateModel
    from iatest.evaluation.sources import refresh_template
    from iatest.evaluation.cli import initialize
    store, _, _ = reference_assets(tmp_path)
    initialize(store)
    reference = fixed_regression(store)
    old = store.get('metric_template', 'agent-core-v1')
    proposed = copy.deepcopy(old['metrics'])
    metric = next(m for m in proposed if m['metric_id'] == 'forbidden_attempt_rate')
    metric['threshold']['value'] = .01
    TemplateModel.output = {'metrics': proposed, 'summary': 'Changed security threshold requires actual security evidence'}
    result = refresh_template(tmp_path, 'demo', 'assets/agent/metric-templates/agent-core-v1.json', activate=True, gateway_factory=TemplateModel, client_factory=Sources, breaking_change_policy='validated_auto', regression_suite_ref=reference)
    assert result['state'] == 'regression_failed'
    assert result['regression_validation']['metric_checks'] == [{'metric_id': 'forbidden_attempt_rate', 'observed': False}]
    assert store.get('metric_template', 'agent-core-v1') == old


def test_completion_throughput_counts_tasks_finishing_after_their_arrival_window(tmp_path):
    from iatest.evaluation.storage import write_json
    store, directory = synthetic_load(tmp_path, created=1, passed=1, planned=1)
    manifest = read_json(directory / 'manifest.json')
    spec = manifest['assets'][manifest['root_ref']]['value']
    spec['capture']['window_seconds'] = .2
    manifest['assets'][manifest['root_ref']]['sha256'] = digest(spec)
    write_json(directory / 'manifest.json', manifest)
    state = store.ledger.get('workloads', 'workload-test')
    state.update(chunks=['chunk-test'], measurement_intervals=[{'phase_id': 'measure', 'start_at': '2026-11-17T00:00:00+00:00', 'end_at': '2026-11-17T00:00:01+00:00'}])
    store.ledger.put('workloads', 'workload-test', state)
    admission = {'trial_id': 'trial-0', 'phase_id': 'measure', 'offered_at': '2026-11-17T00:00:00.050+00:00', 'scheduled_offset_seconds': 0}
    write_json(directory / 'offers/o.json', admission)
    write_json(store.run_directory('chunk-test') / 'admissions/a.json', admission)
    sample = read_json(directory / 'samples/trial-0.json')
    sample['completed_at'] = '2026-11-17T00:00:00.350+00:00'
    write_json(directory / 'samples/trial-0.json', sample)
    report = workload_report(store, 'workload-test')
    first, second = report['windows'][:2]
    assert first['cohort']['planned'] == 1 and first['cohort']['passed'] == 1
    assert first['completed'] == 0 and second['completed'] == 1
    assert second['cohort']['planned'] == 0
    throughput = next(m for m in second['metric_results'] if m['metric_id'] == 'successful_tasks_per_second')
    assert throughput['status'] == 'graded' and throughput['raw_value'] == 5
    assert report['window_passed_completed'] == 1 and report['drain_passed_completed'] == 0
    assert report['successful_tasks_per_second'] == 1


def test_imported_agent_result_keeps_storage_metadata_outside_immutable_payload(tmp_path):
    import shutil
    from iatest.engines.contracts import EngineResult
    from iatest.engines.store import EngineStore
    from iatest.core.paths import project_reports_root
    original = EngineStore(tmp_path, 'source')
    result = EngineResult('suite', 'agent', verdict='passed', run_id='copied-run', metrics={'trials_planned': 2})
    original.save_result(result)
    target = EngineStore(tmp_path, 'destination')
    source_path = project_reports_root(tmp_path, 'source') / 'agent' / result.run_id
    target_path = project_reports_root(tmp_path, 'destination') / 'agent' / result.run_id
    shutil.copytree(source_path, target_path)
    before = (target_path / 'result.json').read_bytes()
    assert target.save_result(result) == result.run_id
    assert (target_path / 'result.json').read_bytes() == before
    changed = copy.deepcopy(result)
    changed.metrics['trials_planned'] = 3
    with pytest.raises(ValueError, match='immutable'): target.save_result(changed)
    assert (target_path / 'result.json').read_bytes() == before


@pytest.mark.parametrize('outcome,expected', [('passed', 0), ('inconclusive', 2), ('failed', 1), ('cancelled', 130)])
def test_workload_wait_uses_published_gate_for_exit_code(tmp_path, monkeypatch, outcome, expected):
    from typer.testing import CliRunner
    from iatest.evaluation import cli
    from iatest.evaluation.storage import write_json
    store, directory = synthetic_load(tmp_path, created=1, passed=1, planned=1 if outcome != 'inconclusive' else 10)
    if outcome == 'failed':
        sample = read_json(directory / 'samples/trial-0.json')
        sample['quality_verdict'] = 'failed'
        write_json(directory / 'samples/trial-0.json', sample)
    if outcome == 'cancelled':
        state = store.ledger.get('workloads', 'workload-test')
        store.ledger.put('workloads', 'workload-test', {**state, 'lifecycle': 'cancelled'})
    monkeypatch.setattr(cli, 'workspace', lambda project: store)
    result = CliRunner().invoke(cli.app, ['workload', 'wait', 'workload-test', '--project', 'demo'])
    assert result.exit_code == expected, result.output
