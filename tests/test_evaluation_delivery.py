import copy
import json
import sys

import pytest
from typer.testing import CliRunner

from iatest.ai.provider import ModelResponse
from iatest.evaluation.contracts import digest, validate_asset
from iatest.evaluation.dataset_governance import duplicates, split_by_family
from iatest.evaluation.metrics import aggregate_metrics
from iatest.evaluation.reporting import select_report
from iatest.evaluation.semantic import calibrate_dataset, judge_run
from iatest.evaluation.service import preflight, run_suite
from iatest.evaluation.stdio import enroll_runner
from iatest.evaluation.storage import EvaluationStore
from test_evaluation_semantic import Model


def reference_assets(root, *, semantic=False):
    store = EvaluationStore(root, 'demo')
    rubric = {'dimensions': {'correctness': 'Match the independently authored refund policy'}, 'reference': '退款期限为7天。'}
    fixture = {'schema_version': 1, 'id': 'policy', 'version': '1', 'handler_ref': 'documents.reference_v1', 'initial_state': {'days': 7, 'documents': [{'id': 'policy', 'text': '退款期限为7天。'}]}, 'scenarios': {'normal': {}}}
    profile = {'schema_version': 1, 'id': 'answer', 'version': '1', 'evaluation_modes': ['active'], 'purposes': ['release_gate', 'diagnostic'], 'requires': {'target_capabilities': [], 'framework_capabilities': ['frozen_reference_query']}, 'required_graders': [{'id': 'fact', 'dimension': 'answer'}], 'dimension_weights': {'answer': 1}, 'selected_metrics': [{'id': 'fact_accuracy', 'version': '1.0'}, {'id': 'success_rate', 'version': '1.0'}], 'critical_metrics': []}
    oracle = {'schema_version': 1, 'id': 'policy-case', 'version': '1', 'case_id': 'policy-case', 'graders': [{'id': 'fact', 'type': 'output_assertion', 'dimension': 'answer', 'weight': 1, 'required': True, 'hard': True, 'assertions': [{'id': 'days', 'path': '/days', 'op': 'eq', 'expected': {'$from': 'state', 'path': '/days'}, 'weight': 1}]}], 'metric_rules': {'fact_accuracy': {'assertions': [{'id': 'days', 'path': '/days', 'op': 'eq', 'expected': 7, 'weight': 1}]}}}
    if semantic:
        profile['required_graders'].append({'id': 'semantic', 'dimension': 'answer'})
        oracle['graders'].append({'id': 'semantic', 'type': 'semantic_advisory', 'dimension': 'answer', 'weight': 1, 'required': True, 'hard': False, 'rubric': rubric})
    case = {'id': 'policy-case', 'family_id': 'policy-holdout', 'partition': 'holdout', 'input': {'messages': [{'id': 'u1', 'role': 'user', 'content': '退款期限是多少天？'}]}, 'profile_ref': 'assets/agent/profiles/answer.json', 'fixture_ref': 'assets/agent/fixtures/policy.json', 'oracle_ref': 'assets/agent/oracles/policy-case.json'}
    data = {'schema_version': 1, 'id': 'policy-data', 'version': '1', 'cases': [case]}
    script = root / 'answer.py'
    script.write_text('''import sys,json
for line in sys.stdin:
 f=json.loads(line)
 if f['type']=='cancel': break
 r=f['request']; s={'protocol_version':'iatest-agent/1','run_id':'remote','request_id':r['request_id'],'trial_id':r['trial_id'],'session_id':r['session_id'],'snapshot_seq':1,'status':'completed','output':{'text':'退款期限为7天。','data':{'days':7}},'input_request':None,'usage':None,'error':None}
 print(json.dumps({'type':'result','snapshot':s}),flush=True)
''', encoding="utf-8")
    enroll_runner(root, 'answer', [sys.executable, str(script)])
    target = {'schema_version': 1, 'id': 'answer', 'version': '1', 'adapter': 'stdio', 'capabilities': {}, 'launch': {'runner_ref': 'answer'}}
    suite = {'schema_version': 1, 'id': 'answer', 'version': '1', 'dataset_ref': 'assets/agent/datasets/policy-data.json', 'target_refs': ['assets/agent/targets/answer.json'], 'trials': 1, 'concurrency': 1, 'trial_budget': {'timeout_ms': 1000}, 'purpose': 'release_gate', 'evaluation_mode': 'active', 'gates': {'success_rate_min': 1}}
    for kind, value in [('fixture', fixture), ('profile', profile), ('oracle', oracle), ('dataset', data), ('target', target), ('suite', suite)]: store.import_asset(kind, value)
    return store, suite, rubric


def test_reference_fixture_is_independent_truth_not_a_fake_order_shop(tmp_path):
    store, _, _ = reference_assets(tmp_path)
    result = run_suite(tmp_path, 'demo', 'assets/agent/suites/answer.json')
    assert result.verdict == 'passed'
    row = store.ledger.list('slots')[0]
    assert row['observability'] == 'O0'  # a frozen reference is not a controlled tool trace
    assert row['metric_results'][0]['raw_value'] == 1
    assert not (store.ledger.directory / 'shops').exists()
    assert store.ledger.permits() == []


def test_calibrated_gate_requires_explicit_revision_and_preserves_execution(tmp_path):
    store, suite, rubric = reference_assets(tmp_path, semantic=True)
    case = copy.deepcopy(store.get('dataset', 'policy-data')['cases'][0])
    case.update(id='calibration-case', family_id='independent-calibration', partition='calibration', gold_scores={'correctness': 4}, calibration_output={'text': '退款期限为7天。', 'data': {'days': 7}})
    case.pop('oracle_ref')
    calibration = {'schema_version': 1, 'id': 'calibration', 'version': '1', 'cases': [case]}
    store.import_asset('dataset', calibration)
    Model.corrupt = False
    # This test isolates revision mechanics; negative-case coverage is verified
    # separately. The limited positive-only calibration is an explicit policy.
    report = calibrate_dataset(tmp_path, 'demo', 'assets/agent/datasets/calibration.json', rubric, gateway_factory=Model, coverage_policy={'require_severe_negative_coverage': False})
    suite.update(version='calibrated', judge={'mode': 'calibrated_gate', 'calibration_id': report['id'], 'calibration_dataset_ref': 'assets/agent/datasets/calibration.json', 'minimum_score': 3, 'rubric': rubric})
    store.import_asset('suite', suite)
    result = run_suite(tmp_path, 'demo', 'assets/agent/suites/answer.json')
    assert result.verdict == 'inconclusive'
    before = select_report(store, result.run_id)
    judged = judge_run(tmp_path, 'demo', result.run_id, gateway_factory=Model)
    assert judged['gate_authority'] and judged['results'][0]['status'] == 'completed'
    revised = select_report(store, result.run_id, revision='latest')
    assert revised['gate_verdict'] == 'passed'
    assert select_report(store, result.run_id) == before
    assert before['trials'][0]['execution'] == revised['trials'][0]['execution']
    assert revised['trials'][0]['grade_revision'] == 2
    # A second evaluation appends to the selected head, never rewrites revision 2.
    judge_run(tmp_path, 'demo', result.run_id, gateway_factory=Model)
    assert select_report(store, result.run_id, revision='latest')['trials'][0]['grade_revision'] == 3


def test_dependency_pin_survives_active_alias_change(tmp_path):
    store, _, _ = reference_assets(tmp_path)
    dataset = store.get('dataset', 'policy-data')
    fixture = store.get('fixture', 'policy')
    dataset.update(version='pinned', dependency_pins={'assets/agent/fixtures/policy.json': digest(fixture)})
    store.import_asset('dataset', dataset)
    fixture.update(version='2', initial_state={'days': 30, 'documents': [{'id': 'policy', 'text': '退款期限为30天。'}]})
    store.import_asset('fixture', fixture)
    frozen = store.freeze('assets/agent/suites/answer.json')
    assert frozen['assets']['assets/agent/fixtures/policy.json']['value']['initial_state']['days'] == 7
    preflight(frozen)


def test_all_failed_costs_and_unknown_usage_are_retained():
    profile = {'selected_metrics': [{'id': 'cost_per_success'}, {'id': 'success_rate'}]}
    cases = [{'id': 'A'}, {'id': 'B'}]
    rows = [{'case_id': 'A', 'repeat_index': 1, 'quality_verdict': 'passed', 'metrics': {'target_cost': {'value': 2}}}, {'case_id': 'B', 'repeat_index': 1, 'quality_verdict': 'failed', 'metrics': {'target_cost': {'value': 3}}}]
    value = aggregate_metrics(rows, cases, 1, profile, {'success_rate': .5, 'success_rate_upper': .5})
    assert value[0]['raw_value'] == 5
    rows[1]['metrics']['target_cost'] = None
    value = aggregate_metrics(rows, cases, 1, profile, {'success_rate': .5, 'success_rate_upper': .5})
    assert value[0]['raw_value'] is None and value[0]['unknown'] == 1


def test_family_partitioning_and_normalized_duplicate_detection():
    cases = [{'id': str(i), 'family_id': 'f' + str(i // 2), 'input': {'messages': [{'id': 'u1', 'role': 'user', 'content': 'ＡＢＣ！' if i % 2 else 'abc'}]}} for i in range(6)]
    split = split_by_family(cases)
    assert all(len({c['partition'] for c in split if c['family_id'] == family}) == 1 for family in {c['family_id'] for c in split})
    assert len(duplicates(cases)['exact']) == 5
    with pytest.raises(ValueError, match='boundaries'):
        validate_asset('dataset', {'schema_version': 1, 'id': 'bad', 'version': '1', 'cases': [{**c, 'profile_ref': 'assets/agent/profiles/p.json', 'partition': 'holdout' if i == 0 else 'development'} for i, c in enumerate(cases)]})


def test_nested_cli_and_schema_exports():
    from iatest.cli import app
    runner = CliRunner()
    for group in ('target', 'dataset', 'research', 'refresh', 'workload', 'judge', 'scheduler', 'runner'):
        assert runner.invoke(app, ['eval', group, '--help']).exit_code == 0
    output = runner.invoke(app, ['eval', 'schemas'])
    assert output.exit_code == 0
    assert len(json.loads(output.stdout)['schemas']) >= 32
