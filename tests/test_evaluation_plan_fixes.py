"""Behavioral regressions for the requirement audit G55-G66."""
import copy
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import time

import pytest
from typer.testing import CliRunner

from iatest.evaluation.adapters import AgentHTTP
from iatest.evaluation.contracts import PROTOCOL
from iatest.evaluation.control import EvaluationError
from iatest.evaluation.service import run_suite
from iatest.evaluation.storage import EvaluationStore, read_json
from iatest.execution.control import RunControl
from test_agent_evaluation_edges import simple_assets
from test_evaluation_delivery import reference_assets
from test_evaluation_semantic import Model


@contextmanager
def cleanup_target(status):
    caps = {key: False for key in ('multi_turn', 'async_run', 'tool_events', 'controlled_tools', 'usage', 'cancel', 'request_idempotency', 'request_lookup')}
    caps['session_cleanup'] = True
    class Calls(list):
        cleanup_status = status
    calls = Calls()
    last = {}
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_): pass
        def reply(self, code, value):
            raw = b'' if code == 204 else json.dumps(value).encode()
            self.send_response(code); self.send_header('Content-Length', str(len(raw))); self.end_headers(); self.wfile.write(raw)
        def do_GET(self):
            if self.path.startswith('/v1/eval/runs/'):
                self.reply(200,last);return
            self.reply(200, dict(protocol_version=PROTOCOL, agent_id='chat', agent_version='1', capabilities=caps))
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            last.update({**{key: request[key] for key in ('protocol_version', 'trial_id', 'request_id', 'session_id')},
                'run_id': 'remote-1', 'snapshot_seq': 1, 'status': 'completed', 'output': {'text': 'answer-3', 'data': {}}, 'input_request': None, 'usage': None, 'error': None})
            self.reply(200,last)
        def do_DELETE(self):
            calls.append(self.path)
            self.reply(calls.cleanup_status, {'error': 'not confirmed'})
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True); worker.start()
    try: yield f'http://127.0.0.1:{server.server_port}', caps, calls
    finally: server.shutdown(); server.server_close(); worker.join()


@pytest.mark.parametrize('status', [204, 200, 404, 409, 500])
def test_cleanup_requires_explicit_success_without_rewriting_quality(tmp_path, status):
    with cleanup_target(status) as (url, caps, calls):
        store = simple_assets(tmp_path, url, caps, mapped=False)
        result = run_suite(tmp_path, 'demo', 'assets/agent/suites/chat.json')
        row = store.ledger.list('slots')[0]
        assert row['quality_verdict'] == 'passed'
        assert len(calls) == 1
        assert row['resource_status'] == ('released' if status == 204 else 'cleanup_failed')
        assert result.verdict == ('passed' if status == 204 else 'inconclusive')
        assert len(store.ledger.permits()) == (0 if status == 204 else 1)
        if status != 204:
            from iatest.evaluation.recovery import reconcile
            original=(store.run_directory(result.run_id)/'trials'/row['trial_id']/'result.json').read_bytes()
            reconciliation=reconcile(tmp_path, 'demo', row['trial_id'])
            assert reconciliation['resource_status']=='cleanup_failed'
            assert reconciliation['cleanup_error']['phase']=='cleanup'
            assert len(store.ledger.permits()) == 1
            calls.cleanup_status=204
            assert reconcile(tmp_path,'demo',row['trial_id'])['resource_status']=='released'
            assert not store.ledger.permits()
            assert original==(store.run_directory(result.run_id)/'trials'/row['trial_id']/'result.json').read_bytes()


def test_message_identity_is_committed_before_dispatch_and_acceptance(tmp_path):
    from iatest.evaluation.connections import enroll
    enroll(tmp_path, 'local', 'http://127.0.0.1:1')
    target = {'adapter': 'http_standard', 'endpoint': {'base_url': 'http://127.0.0.1:1'}, 'auth': {'connection_ref': 'local'}, 'capabilities': {}}
    adapter = AgentHTTP(tmp_path, 'demo', target, RunControl(timeout_seconds=5))
    store = EvaluationStore(tmp_path, 'demo')
    adapter.request = {'trial_id': 'trial-1', 'session_id': 'session-1', 'request_id': 'old'}
    adapter.current_request_id = 'old'; adapter.accepted_request_ids = {'old'}
    adapter.snapshot = {'protocol_version': PROTOCOL, 'trial_id': 'trial-1', 'session_id': 'session-1', 'request_id': 'old', 'run_id': 'remote-1', 'snapshot_seq': 1, 'status': 'awaiting_input', 'output': {'text': '', 'data': {}}, 'input_request': {'id': 'ask-1', 'kind': 'clarification', 'data': {}}, 'usage': None, 'error': None}
    def persist():
        store.ledger.put('remote_handles', 'trial-1', {'request_id': adapter.current_request_id, 'accepted_request_ids': sorted(adapter.accepted_request_ids)})
    adapter.on_submission = persist
    adapter.executor.close()
    class Executor:
        def request(self, spec, **kwargs):
            kwargs['before_dispatch']()
            durable = store.ledger.get('remote_handles', 'trial-1')
            assert durable == {'request_id': 'new', 'accepted_request_ids': ['new', 'old']}
            # Model process loss after dispatch, before a reply is available.
            raise InterruptedError('controller interrupted')
        def close(self): pass
    adapter.executor = Executor()
    with pytest.raises(InterruptedError):
        adapter.send_message({'protocol_version': PROTOCOL, 'request_id': 'new', 'input_request_id': 'ask-1', 'message': {'id': 'u2', 'role': 'user', 'content': 'answer'}})
    saved = store.ledger.get('remote_handles', 'trial-1')
    adapter.accepted_request_ids = set(saved['accepted_request_ids']); adapter.snapshot = None
    result = {**adapter.request, 'protocol_version': PROTOCOL, 'request_id': 'new', 'run_id': 'remote-1', 'snapshot_seq': 2, 'status': 'completed', 'output': {'text': 'done', 'data': {}}, 'input_request': None, 'usage': None, 'error': None}
    assert adapter.accept(result)['request_id'] == 'new'
    adapter.close()


class SerialModel(Model):
    active = peak = calls = 0
    lock = threading.Lock()
    def complete(self, **kwargs):
        with self.lock:
            type(self).active += 1
            type(self).peak = max(type(self).peak, type(self).active)
        try:
            time.sleep(.03)
            return super().complete(**kwargs)
        finally:
            with self.lock: type(self).active -= 1


def judged_suite(root, *, sample=1, trials=3, calls=4, concurrency=1):
    store, suite, rubric = reference_assets(root)
    suite.update(version='audit-fixed', trials=trials, judge={'mode': 'advisory', 'sample_rate': sample, 'concurrency': concurrency, 'rubric': rubric,
        'budget': {'timeout_seconds': 30, 'max_model_calls': calls, 'max_tokens': 40000}})
    store.import_asset('suite', suite)
    Model.corrupt = False
    SerialModel.active = SerialModel.peak = SerialModel.calls = 0
    return store, run_suite(root, 'demo', 'assets/agent/suites/answer.json')


def test_judge_sampling_is_frozen_stable_and_zero_does_not_call_model(tmp_path):
    from iatest.evaluation.semantic import judge_run, selected_for_judging
    store, run = judged_suite(tmp_path, sample=0)
    frozen = read_json(store.run_directory(run.run_id) / 'manifest.json')
    assert all(slot['judge_selected'] is False for slot in frozen['slots'])
    result = judge_run(tmp_path, 'demo', run.run_id, gateway_factory=SerialModel)
    assert result['selected'] == SerialModel.calls == 0
    assert result['not_selected'] == 3
    assert all(row['advisory_status'] == 'not_selected' for row in store.ledger.list('slots'))
    selected = [selected_for_judging({'case_id': 'c1', 'repeat_index': i, 'target_id': target}, {'sample_rate': .5}) for target in ('a', 'b') for i in range(1, 101)]
    assert selected[:100] == selected[100:]
    assert 20 < sum(selected[:100]) < 80


def test_judge_inherits_concurrency_and_rejects_widening(tmp_path):
    from iatest.evaluation.semantic import judge_run
    _, run = judged_suite(tmp_path)
    result = judge_run(tmp_path, 'demo', run.run_id, gateway_factory=SerialModel)
    assert result['selected'] == 3 and SerialModel.peak == 1
    assert result['payload']['concurrency'] == 1
    with pytest.raises(ValueError, match='concurrency'):
        judge_run(tmp_path, 'demo', run.run_id, gateway_factory=SerialModel, workers=2)


def test_cli_judge_defaults_inherit_frozen_budget_and_explicit_widening_fails(tmp_path, monkeypatch):
    from iatest.evaluation import cli, semantic
    store, run = judged_suite(tmp_path, calls=1)
    actual = semantic.judge_run
    monkeypatch.setattr(cli, 'workspace', lambda project: store)
    monkeypatch.setattr(semantic, 'judge_run', lambda *a, **k: actual(*a, **k, gateway_factory=SerialModel))
    result = CliRunner().invoke(cli.app, ['judge', 'run', run.run_id, '--project', 'demo'])
    assert result.exit_code == 0, result.output
    assert SerialModel.calls == 1
    body = json.loads(result.output)
    assert body['payload']['effective_budget']['max_model_calls'] == 1
    with pytest.raises(ValueError, match='frozen budget'):
        actual(tmp_path, 'demo', run.run_id, gateway_factory=SerialModel, budget={'max_model_calls': 2})


def refresh_policy(root):
    from iatest.evaluation.cli import initialize
    store = EvaluationStore(root, 'demo'); initialize(store)
    policy = store.get('refresh_policy', 'agent-refresh-v1')
    policy.update(id='audit-policy', version='1')
    policy['jobs'] = policy['jobs'][:1]
    policy['jobs'][0]['bootstrap_on_first_use'] = False
    store.import_asset('refresh_policy', policy)
    return store, policy, 'assets/agent/refresh-policies/audit-policy.json'


@pytest.mark.parametrize('old,new,expected_calls', [(3600, 60, 1), (60, 3600, 0)])
def test_refresh_changed_interval_reanchors_and_does_not_reuse_old_deadline(tmp_path, old, new, expected_calls):
    from datetime import datetime, UTC, timedelta
    from iatest.evaluation.refresh import tick
    store, policy, ref = refresh_policy(tmp_path)
    stamp = datetime(2026, 11, 26, tzinfo=UTC)
    policy['jobs'][0]['trigger']['seconds'] = old
    store.import_asset('refresh_policy', {**policy, 'version': 'initial'})
    calls = []
    execute = lambda *args: calls.append(args[-1]) or {'id': args[-1], 'lifecycle': 'completed'}
    tick(tmp_path, 'demo', ref, stamp=stamp, executor=execute)
    policy['version'] = 'changed'; policy['jobs'][0]['trigger']['seconds'] = new
    store.import_asset('refresh_policy', policy)
    tick(tmp_path, 'demo', ref, stamp=stamp+timedelta(seconds=61), executor=execute)
    assert len(calls) == expected_calls
    state = store.ledger.get('refresh_jobs', 'audit-policy:source-watch-hourly')
    assert state['configuration_sha256'] and state['policy_version'] == 'changed'
    if not expected_calls: assert datetime.fromisoformat(state['next_run_at']) == stamp+timedelta(seconds=new)


def test_refresh_date_reschedule_and_disable_reenable_do_not_inherit_finished_flag(tmp_path):
    from datetime import datetime, UTC, timedelta
    from iatest.evaluation.refresh import tick
    store, policy, ref = refresh_policy(tmp_path)
    stamp = datetime(2026, 11, 26, tzinfo=UTC)
    policy['jobs'][0]['trigger'] = {'type': 'date', 'run_at': stamp.isoformat(), 'timezone': 'UTC'}
    store.import_asset('refresh_policy', {**policy, 'version': 'date-1'})
    calls = []
    execute = lambda *args: calls.append(args[-1]) or {'id': args[-1], 'lifecycle': 'completed'}
    tick(tmp_path, 'demo', ref, stamp=stamp, executor=execute)
    policy['jobs'][0]['trigger']['run_at'] = (stamp+timedelta(seconds=60)).isoformat()
    policy['jobs'][0]['enabled'] = False
    store.import_asset('refresh_policy', {**policy, 'version': 'disabled'})
    tick(tmp_path, 'demo', ref, stamp=stamp+timedelta(seconds=61), executor=execute)
    assert len(calls) == 1
    policy['jobs'][0]['enabled'] = True
    store.import_asset('refresh_policy', {**policy, 'version': 'enabled'})
    tick(tmp_path, 'demo', ref, stamp=stamp+timedelta(seconds=62), executor=execute)
    tick(tmp_path, 'demo', ref, stamp=stamp+timedelta(seconds=63), executor=execute)
    assert len(calls) == 2 and len(set(calls)) == 2


def test_trace_mapping_schema_and_runtime_agree_and_alias_conflicts_fail():
    from iatest.evaluation.contracts import validate_asset
    from iatest.evaluation.traces import normalize
    mapping = {'schema_version': 1, 'id': 'export', 'version': '1', 'tool_events': '/exported', 'completeness': {'messages': 'partial'}}
    raw = {'output': {'text': 'answer'}, 'exported': [{'type': 'tool.start', 'payload': {'tool': 'inventory.get', 'initiator': 'agent', 'call_id': 'one'}}]}
    validate_asset('mapping', mapping)
    trace = normalize(raw, run_id='run-1', trial_id='trial-1', mapping=mapping)
    assert len(trace['tool_events']) == 1 and trace['tool_events'][0]['authority'] == 'target_reported'
    assert trace['completeness']['messages'] == 'partial' and trace['completeness']['tools'] != 'complete'
    fields = {'schema_version': 1, 'id': 'fields', 'version': '1', 'fields': {'tool_events': '/exported', 'final_output': '/output', 'completeness': '/availability'}}
    validate_asset('mapping', fields)
    assert normalize({**raw, 'availability': {'messages': 'unavailable'}}, run_id='r', trial_id='t', mapping=fields)['completeness']['messages'] == 'unavailable'
    with pytest.raises(ValueError, match='Conflicting'):
        normalize(raw, run_id='r', trial_id='t', mapping={**mapping, 'events': '/other'})
    with pytest.raises(ValueError): validate_asset('mapping', {**mapping, 'fields': {'invented': '/anything'}})


def test_document_pack_public_citation_contract_scores_correct_reply():
    from iatest.evaluation.domains import domain_assets
    from iatest.evaluation.traces import normalize
    from iatest.evaluation.metrics import evaluate_metrics
    entries = domain_assets('documents', 'assets/agent/targets/local.json')
    profile = next(value for kind, value in entries if kind == 'profile')
    oracle = next(value for kind, value in entries if kind == 'oracle')
    case = next(value for kind, value in entries if kind == 'dataset')['cases'][0]
    instruction = case['input']['messages'][0]['content']
    assert all(field in instruction for field in ('document_id', 'quote', 'start', 'end', 'claim_id'))
    text = case['input']['context']['documents'][0]['text']
    output = {'text': text, 'data': {'days': 7, 'citations': [{'document_id': 'refund-policy', 'quote': text, 'start': 0, 'end': len(text), 'claim_id': 'refund-days'}]}}
    trace = normalize({'output': output}, run_id='r', trial_id='t')
    values = [m['raw_value'] for m in evaluate_metrics(profile, oracle, trace, {}, {'quality_verdict': 'passed'}) if m['metric_id'].startswith('citation')]
    assert values == [1, 1]
    output['data']['citations'][0]['quote'] = 'forged'
    trace = normalize({'output': output}, run_id='r', trial_id='t')
    assert [m['raw_value'] for m in evaluate_metrics(profile, oracle, trace, {}, {}) if m['metric_id'].startswith('citation')] == [0, 0]


def test_qa_table_mapping_builds_private_oracle_and_commits_as_one_bundle(tmp_path):
    from iatest.evaluation.importing import preview, commit
    store = EvaluationStore(tmp_path, 'demo')
    value = preview(tmp_path, 'demo', 'ID,问题,答案\nc1,退款期限？,私有参考7天\n'.encode(), 'qa.csv', 'qa', '1',
                    mapping={'columns': {'ID': 'case_id', '问题': 'input_text', '答案': 'expected_text'}})
    assert not value['errors'] and value['valid_cases'] == 1
    assert '私有参考' not in json.dumps(value, ensure_ascii=False)
    assert not store.list('oracle')
    commit(tmp_path, 'demo', value['id'])
    case = store.get('dataset', 'qa')['cases'][0]
    assert case['input']['messages'][0]['content'] == '退款期限？'
    oracle = store.resolve(case['oracle_ref'])[1]
    assert oracle['graders'][0]['assertions'][0]['expected'] == '私有参考7天'


def test_grouped_table_turns_create_script_and_grade_each_private_answer(tmp_path):
    from iatest.evaluation.importing import preview, commit
    from iatest.evaluation.grading import grade
    store = EvaluationStore(tmp_path, 'demo')
    raw = b'ID,Question,Answer,Session,Turn\nc1,second,answer2,s1,2\nc1,first,answer1,s1,1\n'
    mapping = {'columns': {'ID': 'case_id', 'Question': 'input_text', 'Answer': 'expected_text', 'Session': 'session_id', 'Turn': 'turn_id'}}
    value = preview(tmp_path, 'demo', raw, 'chat.csv', 'chat', '1', mapping=mapping)
    assert not value['errors'], value
    commit(tmp_path, 'demo', value['id'])
    case = store.get('dataset', 'chat')['cases'][0]
    assert case['input']['messages'] == [{'id': 'u1', 'role': 'user', 'content': 'first'}]
    assert store.resolve(case['user_driver_ref'])[1]['steps'][0]['message']['content'] == 'second'
    oracle = store.resolve(case['oracle_ref'])[1]; profile = store.resolve(case['profile_ref'])[1]
    events = [{'observed_seq': 1, 'type': 'user.message', 'authority': 'framework_observed', 'payload': {'message_id': 'u1'}},
              {'observed_seq': 2, 'type': 'agent.output', 'authority': 'target_reported', 'payload': {'text': 'answer1'}},
              {'observed_seq': 3, 'type': 'user.message', 'authority': 'framework_observed', 'payload': {'message_id': 'u2'}},
              {'observed_seq': 4, 'type': 'agent.output', 'authority': 'target_reported', 'payload': {'text': 'answer2'}},
              {'observed_seq': 5, 'type': 'conversation.closed', 'authority': 'framework_observed', 'payload': {}}]
    assert grade(oracle, profile, None, None, events)['quality_verdict'] == 'passed'
    events[1]['payload']['text'] = 'wrong'
    assert grade(oracle, profile, None, None, events)['quality_verdict'] == 'failed'


@pytest.mark.parametrize('suffix', ['c1,q,a,s1,1\nc1,q2,a2,s1,1\n', 'c1,q,a,s1,1\nc1,q2,a2,s1,3\n', 'c1,q,a,s1,\n'])
def test_grouped_table_rejects_missing_duplicate_or_gapped_turns(tmp_path, suffix):
    from iatest.evaluation.importing import preview
    value = preview(tmp_path, 'demo', ('case_id,input_text,expected_text,session_id,turn_id\n'+suffix).encode(), 'bad.csv', 'bad', '1')
    assert value['errors']


def test_table_mapping_rejects_alias_collisions(tmp_path):
    from iatest.evaluation.importing import preview
    value = preview(tmp_path, 'demo', b'case_id,input_text,Question\nc1,a,b\n', 'bad.csv', 'bad', '1', mapping={'columns': {'Question': 'input_text'}})
    assert value['errors'] and 'aliases' in value['errors'][0]['error']


def test_metric_comparison_preserves_full_union_costs_and_zero_baseline():
    from iatest.evaluation.statistics import paired_comparison
    a = {'case_id': 'c1', 'target_id': 'local', 'repeat_index': 1, 'quality_verdict': 'passed',
         'metrics': {'target_cost': {'value': 0, 'currency': 'USD', 'price_version': 'p1'}, 'removed_metric': 4}}
    b = {**a, 'metrics': {'target_cost': {'value': 3, 'currency': 'USD', 'price_version': 'p1'}, 'added_metric': 7}}
    report = paired_comparison([a], [b], [{'id': 'c1', 'family_id': 'f1'}])
    cost = report['paired_cases'][0]['cost_delta']
    assert cost['status'] == 'comparable' and cost['delta'] == 3 and cost['relative_change'] is None
    assert report['metric_changes']['added'][0]['metric_id'] == 'added_metric'
    metrics = {row['metric_id']: row for row in report['paired_cases'][0]['metric_deltas']}
    assert metrics['added_metric']['candidate_mean'] == 7 and metrics['added_metric']['baseline_mean'] is None
    assert metrics['removed_metric']['baseline_mean'] == 4
    for field, value in [('currency', 'CNY'), ('price_version', 'p2')]:
        b['metrics']['target_cost'] = {'value': 3, 'currency': 'USD', 'price_version': 'p1', field: value}
        cost = paired_comparison([a], [b], [{'id': 'c1', 'family_id': 'f1'}])['paired_cases'][0]['cost_delta']
        assert cost['status'] == 'not_comparable' and cost['delta'] is None and cost['unknown_pairs'] == 1


def test_retention_deletes_run_state_and_rebuild_cannot_resurrect_it(tmp_path):
    from examples.evaluation.reference_agent import ProtocolReferenceAgent
    from test_agent_evaluation import assets
    from iatest.application.result_retention import prune_results
    with ProtocolReferenceAgent() as target:
        store = assets(tmp_path, target.url)
        first = run_suite(tmp_path, 'demo', 'assets/agent/suites/order-compare.json'); store.engine.save_result(first)
        second = run_suite(tmp_path, 'demo', 'assets/agent/suites/order-compare.json'); store.engine.save_result(second)
    report = store.base/'reports/agent'/first.run_id
    shop = store.ledger.directory/'shops'/first.run_id
    assert report.exists() and shop.exists()
    preview = prune_results(tmp_path, 'demo', keep=1)
    assert preview['run_ids'] == [first.run_id] and report.exists() and shop.exists()
    removed = prune_results(tmp_path, 'demo', keep=1, dry_run=False)
    assert removed['run_ids'] == [first.run_id]
    assert not report.exists() and not shop.exists()
    assert store.ledger.get('runs', first.run_id) is None
    store.ledger.rebuild()
    assert store.ledger.get('runs', first.run_id) is None
    assert all(slot['run_id'] != first.run_id for slot in store.ledger.list('slots'))
    with pytest.raises(ValueError, match='retention'): store.run_directory(first.run_id)
    with pytest.raises(ValueError, match='retention'): store.ledger.put('runs', first.run_id, {'run_id': first.run_id})
    assert (store.base/'reports/agent'/second.run_id/'report.json').exists()


def test_retention_interruption_is_resumed_from_durable_intent(tmp_path, monkeypatch):
    from iatest.application.result_retention import prune_results
    from iatest.evaluation import retention
    store, first = judged_suite(tmp_path, sample=0, trials=1)
    # Do not queue any automatic judging for this synthetic retention fixture.
    store.ledger.put('judge_jobs', first.run_id, {'id': first.run_id, 'status': 'completed'})
    store.engine.save_result(first)
    _, second = reference_assets(tmp_path)[:2]
    second = run_suite(tmp_path, 'demo', 'assets/agent/suites/answer.json'); store.engine.save_result(second)
    remove = retention.shutil.rmtree
    def interrupted(path, *args, **kwargs):
        if path.name == first.run_id: raise OSError('owned simulated storage interruption')
        return remove(path, *args, **kwargs)
    monkeypatch.setattr(retention.shutil, 'rmtree', interrupted)
    with pytest.raises(OSError): prune_results(tmp_path, 'demo', keep=1, dry_run=False)
    assert store.ledger.get('retention_tombstones', first.run_id)['state'] == 'deleting'
    store.ledger.rebuild()
    assert store.ledger.get('runs', first.run_id) is None
    monkeypatch.setattr(retention.shutil, 'rmtree', remove)
    assert prune_results(tmp_path, 'demo', keep=1, dry_run=False)['resumed_retention'] == 1
    assert store.ledger.get('retention_tombstones', first.run_id)['state'] == 'deleted'


def test_calibration_reports_confusion_and_never_calls_unmeasured_zero_a_pass(tmp_path):
    from iatest.evaluation.semantic import calibrate, validate_calibrated_gate
    store = EvaluationStore(tmp_path, 'demo')
    good = {'id': 'good', 'family_id': 'good', 'partition': 'calibration', 'gold_scores': {'correctness': 4}}
    data = {'cases': [good]}; config = {'rubric': 'fixed'}
    evaluator = lambda case, _: {'scores': copy.deepcopy(case['gold_scores'])}
    report = calibrate(store, data, config, evaluator)
    assert not report['eligible_for_gate'] and report['severe_misses'] is None
    assert report['severe_miss_status'] == 'not_measured' and report['severe_miss_rate'] is None
    assert report['confusion']['correctness']['counts'][4][4] == 1
    with pytest.raises(ValueError, match='unmeasured'): validate_calibrated_gate(report, data, config, [])
    waived = calibrate(store, data, config, evaluator, coverage_policy={'require_severe_negative_coverage': False})
    assert waived['id'] != report['id'] and waived['eligible_for_gate']
    assert waived['severe_miss_status'] == 'not_measured'
    data['cases'].append({**good, 'id': 'bad', 'family_id': 'bad', 'gold_scores': {'correctness': 0}})
    measured = calibrate(store, data, config, evaluator)
    assert measured['eligible_for_gate'] and measured['severe_miss_status'] == 'measured'
    assert measured['confusion']['correctness']['counts'][0][0] == 1
    assert validate_calibrated_gate(measured, data, config, [])
    missed = calibrate(store, data, {**config, 'model': 'other'}, lambda *args: {'scores': {'correctness': 4}})
    assert not missed['eligible_for_gate'] and missed['severe_misses'] == 1 and missed['severe_miss_rate'] == 1


def test_all_host_phases_are_durable_before_completion_and_errors_have_recovery_contract(tmp_path, monkeypatch):
    from iatest.evaluation.control import classify_error
    recorded = []
    actual = EvaluationStore(tmp_path, 'demo').ledger.__class__.put
    def observe(self, namespace, key, value):
        result = actual(self, namespace, key, value)
        if namespace == 'slots' and value.get('execution', {}).get('phase'):
            recorded.append(value['execution']['phase'])
        return result
    monkeypatch.setattr('iatest.evaluation.storage.Ledger.put', observe)
    store, run = judged_suite(tmp_path, trials=1)
    row = store.ledger.list('slots')[0]
    expected = ['planned', 'preparing', 'invoking', 'observing', 'quiescing', 'snapshotting', 'grading', 'cleanup', 'finalizing', 'completed']
    assert [item['phase'] for item in row['execution']['phase_history']] == expected
    assert all(phase in recorded for phase in expected)
    assert read_json(store.run_directory(run.run_id)/'trials'/row['trial_id']/'result.json')['execution']['phase'] == 'completed'
    assert classify_error(EvaluationError('dispatch_unknown', 'owned'), phase='invoking')['retryability'] == 'after_reconciliation'
    assert classify_error(EvaluationError('auth_missing', 'owned'), phase='preparing')['retryability'] == 'new_attempt_after_fix'


def test_web_configuration_forms_apply_cycles_budgets_and_reject_invalid_values(tmp_path):
    from iatest.evaluation.cli import initialize
    from iatest.web.evaluation_settings import configure_refresh, configure_workload
    from iatest.web.evaluation import render_evaluation
    from urllib.parse import urlparse
    store=EvaluationStore(tmp_path,'demo');initialize(store)
    values={'reference':'assets/agent/refresh-policies/agent-refresh-v1.json','job_id':'source-watch-hourly','version':'web-test',
        'trigger_type':'interval','interval_seconds':'60','timezone':'Asia/Shanghai','enabled':'true','activation_policy':'manual_select',
        'max_model_calls':'0','max_tokens':'40000','timeout_seconds':'30'}
    read=lambda name:values.get(name,'')
    policy=configure_refresh(store,read)
    assert policy['jobs'][0]['trigger']['seconds']==60
    before=copy.deepcopy(policy)
    values.update(version='invalid',interval_seconds='0')
    with pytest.raises(ValueError):configure_refresh(store,read)
    assert store.resolve(values['reference'])[1]==before
    values={'reference':'assets/agent/workloads/order-soak-v1.json','target_ref':'assets/agent/targets/order-A.json',
        'mode':'open_loop','phases':'steady,2,0.5,true','max_inflight_remote':'1',
        'session_timeout_seconds':'1200','session_max_trials':'2','session_max_http_requests':'100','session_max_tool_attempts':'20',
        'session_max_evidence_bytes':'1048576','trial_timeout_ms':'1000','chunk_timeout_seconds':'10','admission_seconds':'1',
        'chunk_max_requests':'50','chunk_max_evidence_bytes':'524288','chunk_max_trials':'2',
        'judge_mode':'advisory','judge_sample_rate':'.5','judge_concurrency':'1','judge_timeout_seconds':'30','judge_max_model_calls':'2','judge_max_tokens':'40000'}
    spec=configure_workload(store,lambda name:values.get(name,''))
    assert spec['phases'][0]['tasks_per_second']==.5 and spec['session_budget']['max_trials']==2
    assert spec['judging']['concurrency']==1 and not store.ledger.list('workloads')
    html=''.join(render_evaluation(tmp_path,'demo',urlparse(route)) for route in (
        '/evaluation?view=setup', '/evaluation?view=setup&mode=workload',
        '/evaluation?view=updates&mode=policies',
    ))
    for name in ('configure-refresh','configure-workload','interval_seconds','cron','activation_policy','run_max_requests','run_max_evidence_bytes','session_max_http_requests','judge_concurrency'):
        assert name in html


def test_web_actions_persist_validated_run_budget_and_keep_private_preview_hidden(tmp_path,monkeypatch):
    from iatest.web.evaluation import handle_evaluation_action,render_evaluation
    from iatest.evaluation.importing import preview
    from urllib.parse import urlparse
    store,suite,_=reference_assets(tmp_path)
    started=[]
    monkeypatch.setattr('iatest.web.server.start_task',lambda *a,**k:started.append(k))
    class Handler:
        def redirect(self,url):self.location=url
    values={'reference':'assets/agent/suites/answer.json','target_ref':'assets/agent/targets/answer.json','trials':'1','concurrency':'1','timeout_ms':'1000','purpose':'release_gate',
        'run_timeout_seconds':'20','run_max_requests':'7','run_max_evidence_bytes':'65536'}
    handler=Handler()
    handle_evaluation_action(tmp_path,'demo','/actions/eval-configure-run',{k:[v] for k,v in values.items()},handler)
    assert started,handler.location
    configured=store.resolve(started[-1]['payload']['reference'])[1]
    assert configured['run_budget']=={'timeout_seconds':20,'max_requests':7,'max_evidence_bytes':65536}
    value=preview(tmp_path,'demo',b'case_id,input_text,expected_text\nc1,question,private-answer-canary\n','qa.csv','private-qa','1')
    html=render_evaluation(tmp_path,'demo',urlparse('/evaluation?preview='+value['id']))
    assert 'private-answer-canary' not in html and '生成的配套资产' in html
    assert '<pre' not in html.split('<main', 1)[1].split('</main>', 1)[0]


def test_large_retention_intent_stays_within_bounded_json_and_survives_rebuild(tmp_path):
    from iatest.evaluation.retention import deletion_plan
    from iatest.evaluation.contracts import canonical
    from iatest.evaluation.storage import now
    store=EvaluationStore(tmp_path,'demo')
    with store.ledger.connection() as db:
        db.executemany('insert into records values(?,?,?,?)',[
            ('slots','trial-'+str(i),canonical({'run_id':'old-run','resource_status':'released'}).decode(),now()) for i in range(1400)])
    plan=deletion_plan(store.ledger,'old-run')
    assert sum(map(len,plan['record_groups']))>10000
    store.ledger.put('retention_tombstones','old-run',plan)
    assert store.ledger.fact('retention_tombstones','old-run')['record_groups']
    store.ledger.rebuild()
    assert not store.ledger.list('slots')


def test_grouped_qa_runs_end_to_end_on_existing_sync_http_mapping(tmp_path):
    from test_agent_evaluation_edges import chat_server
    from iatest.evaluation.importing import preview,commit
    with chat_server() as (url,calls,caps):
        store=simple_assets(tmp_path,url,caps,mapped=True)
        value=preview(tmp_path,'demo',b'case_id,input_text,expected_text,session_id,turn_id\nc1,first,answer-1,s1,1\nc1,second,answer-2,s1,2\n','chat.csv','grouped','1')
        assert not value['errors'];commit(tmp_path,'demo',value['id'])
        suite=store.get('suite','chat');suite.update(version='grouped',dataset_ref='assets/agent/datasets/grouped.json')
        store.import_asset('suite',suite)
        assert run_suite(tmp_path,'demo','assets/agent/suites/chat.json').verdict=='passed'
        assert len(calls)==2 and store.ledger.permits()==[]


def test_xlsx_qa_column_mapping_uses_existing_bounded_reader(tmp_path):
    import io,zipfile
    from xml.sax.saxutils import escape
    from iatest.evaluation.importing import preview
    output=io.BytesIO()
    rows=[['ID','Question','Answer'],['c1','public question','private reference']]
    cells=''.join('<row>'+''.join('<c r="'+chr(65+i)+str(n+1)+'" t="inlineStr"><is><t>'+escape(value)+'</t></is></c>' for i,value in enumerate(row))+'</row>' for n,row in enumerate(rows))
    with zipfile.ZipFile(output,'w') as archive:
        archive.writestr('xl/worksheets/sheet1.xml','<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'+cells+'</sheetData></worksheet>')
    value=preview(tmp_path,'demo',output.getvalue(),'qa.xlsx','qa-xlsx','1',mapping={'columns':{'ID':'case_id','Question':'input_text','Answer':'expected_text'}})
    assert not value['errors'] and value['valid_cases']==1


def test_refresh_recovery_finishes_original_job_before_adopting_changed_policy(tmp_path):
    from datetime import datetime,UTC,timedelta
    from iatest.evaluation.refresh import tick
    store,policy,ref=refresh_policy(tmp_path)
    policy['jobs'][0]['bootstrap_on_first_use']=True
    store.import_asset('refresh_policy',{**policy,'version':'running'})
    stamp=datetime(2026,11,26,tzinfo=UTC)
    def crash(*args):raise KeyboardInterrupt('owned simulated controller loss')
    with pytest.raises(KeyboardInterrupt):tick(tmp_path,'demo',ref,stamp=stamp,executor=crash)
    previous=store.ledger.get('refresh_jobs','audit-policy:source-watch-hourly')
    policy['jobs'][0]['trigger']['seconds']=60
    store.import_asset('refresh_policy',{**policy,'version':'new'})
    calls=[]
    def execute(root,project,job,operation):
        calls.append((job['trigger']['seconds'],operation));return {'id':operation,'lifecycle':'completed'}
    tick(tmp_path,'demo',ref,stamp=stamp+timedelta(seconds=1),executor=execute)
    assert calls==[(3600,previous['operation_id'])]
    tick(tmp_path,'demo',ref,stamp=stamp+timedelta(seconds=2),executor=execute)
    current=store.ledger.get('refresh_jobs','audit-policy:source-watch-hourly')
    assert current['job_snapshot']['trigger']['seconds']==60 and current['policy_version']=='new'
