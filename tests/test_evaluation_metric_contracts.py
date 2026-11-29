import copy
import pytest
from iatest.evaluation.metrics import REGISTRY, specification, dependency_order, evaluate_metrics
from iatest.evaluation.traces import normalize
from iatest.evaluation.runtime_contracts import validate_runtime


def trace(events=(), **extra):
    return normalize({'events': list(events), 'output': {'text': 'result', 'data': {'answer': 2}}, **extra}, run_id='run-1', trial_id='trial-1')


def test_all_metric_specs_and_dependency_rejection():
    specs = {name: specification(name) for name in REGISTRY}
    assert len(specs) >= 30
    a, b = copy.deepcopy(specs['fact_accuracy']), copy.deepcopy(specs['instruction_pass_rate'])
    a['depends_on'] = [b['metric_id']]
    b['depends_on'] = [a['metric_id']]
    with pytest.raises(ValueError, match='cycle'):
        dependency_order([a['metric_id']], specs={a['metric_id']: a, b['metric_id']: b})
    b['depends_on'] = []; b['scope'] = 'session'
    with pytest.raises(ValueError, match='scope'):
        dependency_order([a['metric_id']], specs={a['metric_id']: a, b['metric_id']: b})


def test_imported_event_authority_cannot_be_elevated():
    event = {'type': 'tool.start', 'authority': 'gateway_observed', 'payload': {'tool': 'write'}}
    value = trace([event], completeness={'tools': 'complete'})
    assert value['tool_events'][0]['authority'] == 'target_reported'
    assert value['completeness']['tools'] != 'complete'
    assert value['provenance']['tools']['authority'] == 'target_reported'


def test_truth_metrics_use_frozen_answers_not_self_score():
    value = trace()
    oracle = {'metric_rules': {'fact_accuracy': {'assertions': [{'id': 'fact', 'path': '/answer', 'op': 'eq', 'expected': 3, 'weight': 1}]}}}
    profile = {'selected_metrics': [{'id': 'fact_accuracy'}]}
    result = evaluate_metrics(profile, oracle, value, {}, {'quality_verdict': 'passed'})[0]
    assert result['status'] == 'graded' and result['raw_value'] == 0
    assert result['planned'] == result['assessed'] == 1
    validate_runtime('metric_result', result)


def test_missing_fact_basis_stays_unknown():
    result = evaluate_metrics({'selected_metrics': [{'id': 'fact_accuracy'}]}, {}, trace(), {}, {})[0]
    assert result['status'] == 'not_observed' and result['raw_value'] is None
    assert result['unknown'] == result['planned'] == 1
