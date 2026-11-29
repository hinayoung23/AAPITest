import copy
import json
import pytest
from iatest.ai.provider import ModelResponse
from iatest.evaluation.contracts import digest
from iatest.evaluation.semantic import judge_trial, append_revision, calibrate, validate_calibrated_gate
from iatest.evaluation.storage import EvaluationStore
from iatest.evaluation.traces import normalize

class Model:
    calls = 0
    corrupt = False
    def __init__(self, config): pass
    def complete(self, **kwargs):
        type(self).calls += 1
        value = json.loads(kwargs['messages'][1]['content'])
        quote = {'view_id': value['view_id'], 'view_sha256': value['view_sha256'], 'source_path': '/candidate_response', 'start': 0, 'end': 2, 'quote': '错字' if self.corrupt else '退款', 'dimension': 'correctness'}
        answer = {'scores': {'correctness': 4}, 'evidence_refs': [quote], 'uncertainty': 'low', 'review_required': False, 'reason': 'Matches supplied reference'}
        return ModelResponse(json.dumps(answer))


@pytest.mark.parametrize('configured,output_cap,total_budget,expected',[
    (9000,None,40000,9000),
    (9000,1500,40000,1500),
    (24000,None,9000,None),
])
def test_judge_respects_configured_output_and_total_operation_budget(tmp_path,configured,output_cap,total_budget,expected):
    from iatest.core.config import update_config
    update_config(tmp_path,lambda config:config['llm']['master'].update(default_output_tokens=configured))
    class CapturingModel(Model):
        limits=[]
        def complete(self,**kwargs):
            self.limits.append(kwargs['max_tokens'])
            return super().complete(**kwargs)
    Model.corrupt=False
    store=EvaluationStore(tmp_path,'demo')
    trace=normalize({'output':{'text':'退款期限为7天。'}},run_id='run-1',trial_id='trial-1')
    budget={'max_model_calls':1,'max_tokens':total_budget,'timeout_seconds':15}
    if output_cap is not None:budget['max_output_tokens']=output_cap
    result=judge_trial(store,{'run_id':'run-1','trial_id':'trial-1'},trace,{},
        {'dimensions':{'correctness':'Match frozen policy'},'reference':'退款期限为7天。'},
        budget=budget,gateway_factory=CapturingModel)
    assert result['advisory_status']=='completed'
    if expected is None:
        assert 128<=CapturingModel.limits[0]<total_budget
        assert result['judge_usage']['tokens']<=total_budget
    else:assert CapturingModel.limits==[expected]


def test_judge_binds_exact_view_and_caches_only_valid_answers(tmp_path):
    store = EvaluationStore(tmp_path, 'demo')
    trace = normalize({'output': {'text': '退款期限为7天。'}}, run_id='run-1', trial_id='trial-1')
    slot = {'run_id': 'run-1', 'trial_id': 'trial-1'}
    rubric = {'dimensions': {'correctness': 'Match the frozen policy'}, 'reference': '退款期限为7天。'}
    Model.calls = 0; Model.corrupt = False
    first = judge_trial(store, slot, trace, {}, rubric, gateway_factory=Model)
    second = judge_trial(store, slot, trace, {}, rubric, gateway_factory=Model)
    assert first['Q_semantic'] == second['Q_semantic'] == 100
    assert second['cached'] and Model.calls == 1
    Model.corrupt = True
    with pytest.raises(ValueError, match='quote'):
        judge_trial(store, slot, trace, {}, {**rubric, 'reference': 'new'}, gateway_factory=Model)
    assert len(store.ledger.list('semantic_cache')) == 1
    Model.corrupt = False


def test_revisions_are_immutable_and_reject_stale_parent(tmp_path):
    store = EvaluationStore(tmp_path, 'demo')
    original = {'run_id': 'run-1', 'trial_id': 'trial-1', 'grade_revision': 1, 'quality_verdict': 'failed'}
    revised = {**original, 'quality_verdict': 'passed'}
    result = append_revision(store, 'trial-1', original, revised, actor='reviewer', reason='Corrected evidence')
    assert result['revision'] == 2 and original['quality_verdict'] == 'failed'
    with pytest.raises(ValueError, match='changed'):
        append_revision(store, 'trial-1', original, revised, actor='reviewer', reason='stale')


def test_calibration_freezes_judge_and_rejects_holdout_overlap(tmp_path):
    store = EvaluationStore(tmp_path, 'demo')
    data = {'cases': [{'id': 'C1', 'family_id': 'family-calibration', 'partition': 'calibration', 'gold_scores': {'correctness': 4}}]}
    config = {'model': 'frozen', 'rubric': 'v1'}
    report = calibrate(store, data, config, lambda case, cfg: {'scores': {'correctness': 4}}, coverage_policy={'require_severe_negative_coverage': False})
    assert validate_calibrated_gate(report, data, config, ['holdout-family'])
    with pytest.raises(ValueError, match='overlap'):
        validate_calibrated_gate(report, data, config, ['family-calibration'])
