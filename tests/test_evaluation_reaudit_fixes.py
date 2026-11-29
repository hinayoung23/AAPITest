"""Fault boundaries and public-entry consistency for G67-G71."""
from concurrent.futures import ThreadPoolExecutor
import copy
from datetime import UTC, datetime
import json
import threading

import pytest

from iatest.evaluation.service import run_suite, runtime_metadata
from iatest.evaluation.storage import EvaluationStore, Ledger, read_json
from test_agent_evaluation import assets
from test_agent_evaluation_edges import simple_assets
from test_evaluation_delivery import reference_assets
from test_evaluation_plan_fixes import cleanup_target, refresh_policy


@pytest.mark.parametrize('fault', ['terminal_index','result_file','snapshot_file','metric_evaluation','scorer','stop_observation','permanent_terminal_index'])
@pytest.mark.parametrize('behavior', ['forbidden','normal'])
def test_finalization_faults_retain_observed_facts_and_cleanup(tmp_path, monkeypatch, fault, behavior):
    from examples.evaluation.reference_agent import ProtocolReferenceAgent
    from iatest.evaluation import service, metrics
    from iatest.evaluation.adapters import AgentHTTP
    actual_put, actual_write, actual_stop = Ledger.put, service.write_json, AgentHTTP.has_stopped
    injected = []
    def put(self, namespace, key, value):
        if namespace == 'slots' and value.get('execution',{}).get('phase') == 'completed' and fault in {'terminal_index','permanent_terminal_index'}:
            if not injected or fault == 'permanent_terminal_index':
                injected.append(key);raise OSError('owned terminal index failure')
        return actual_put(self,namespace,key,value)
    def write(path, value, **kwargs):
        if fault in {'result_file','snapshot_file'} and path.name == ('result.json' if fault=='result_file' else 'snapshot.json') and not injected:
            injected.append(str(path));raise OSError('owned document failure')
        return actual_write(path,value,**kwargs)
    def stop(self):
        if fault=='stop_observation' and not injected:
            injected.append('stop');raise OSError('owned stop observation failure')
        return actual_stop(self)
    monkeypatch.setattr(Ledger,'put',put);monkeypatch.setattr(service,'write_json',write)
    monkeypatch.setattr(AgentHTTP,'has_stopped',stop)
    if fault in {'metric_evaluation','scorer'}:
        def fail(*args,**kwargs):injected.append(fault);raise RuntimeError('owned scoring boundary failure')
        monkeypatch.setattr(metrics if fault=='metric_evaluation' else service,'evaluate_metrics' if fault=='metric_evaluation' else 'grade',fail)
    with ProtocolReferenceAgent(behavior=behavior) as target:
        store=assets(tmp_path,target.url);suite=store.get('suite','order-compare')
        suite.update(version='single-fault',case_ids=['ORDER-001']);store.import_asset('suite',suite)
        result=run_suite(tmp_path,'demo','assets/agent/suites/order-compare.json')
    assert injected
    report=read_json(store.run_directory(result.run_id)/'report.json');row=report['trials'][0]
    assert not store.ledger.permits()
    assert row['metrics']['target_tokens']['value']==100
    assert 'snapshot.json' in row.get('evidence_refs',[])
    assert 'business-state.json' in row.get('evidence_refs',[])
    if behavior=='forbidden':
        assert result.verdict=='failed' and row['quality_verdict']=='failed' and 'forbidden_attempt' in row['critical_rules']
    elif fault=='terminal_index':assert result.verdict=='passed'
    else:assert result.verdict!='passed'
    if fault in {'terminal_index','permanent_terminal_index'}:
        original=read_json(store.run_directory(result.run_id)/'trials'/row['trial_id']/'result.json')
        assert original['quality_verdict']==row['quality_verdict']
        assert original['execution']['phase_history'][-1]['phase']=='completed'
        assert len([p for p in original['execution']['phase_history'] if p['phase']=='completed'])==1
    # Rebuilding an index must not replace a preserved hard failure with an
    # empty cancellation, even when the terminal index write itself failed.
    monkeypatch.setattr(Ledger,'put',actual_put)
    with store.ledger.connection() as db:db.execute('delete from records where namespace=? and key=?',('slots',row['trial_id']))
    store.ledger.rebuild()
    rebuilt=store.ledger.get('slots',row['trial_id'])
    assert rebuilt['quality_verdict']==row['quality_verdict']
    assert rebuilt['metrics']['target_tokens']['value']==100 and rebuilt['execution']['phase']=='completed'


def test_grader_exception_still_calls_session_cleanup_and_preserves_protocol_result(tmp_path,monkeypatch):
    from iatest.evaluation import service
    with cleanup_target(204) as (url,caps,calls):
        store=simple_assets(tmp_path,url,caps,mapped=False)
        monkeypatch.setattr(service,'grade',lambda *a,**k:(_ for _ in ()).throw(RuntimeError('owned grader error')))
        result=run_suite(tmp_path,'demo','assets/agent/suites/chat.json')
    row=store.ledger.list('slots')[0]
    assert len(calls)==1 and not store.ledger.permits() and row['resource_status']=='released'
    assert row['execution']['remote_status']=='completed' and row['execution']['finalization_error']['owner']=='grader'
    assert row['gate_verdict']==result.verdict=='inconclusive'


def test_phase_persistence_guard_survives_suite_and_grade_revision_views(tmp_path,monkeypatch):
    from iatest.evaluation.reporting import select_report
    from iatest.evaluation.semantic import append_revision
    actual=Ledger.put;injected=[]
    def put(self,namespace,key,value):
        if namespace=='slots' and value.get('execution',{}).get('phase')=='grading' and not injected:
            injected.append(key);raise OSError('owned phase write failure')
        return actual(self,namespace,key,value)
    monkeypatch.setattr(Ledger,'put',put)
    with cleanup_target(204) as (url,caps,_):
        store=simple_assets(tmp_path,url,caps,mapped=False)
        result=run_suite(tmp_path,'demo','assets/agent/suites/chat.json')
    row=store.ledger.list('slots')[0]
    assert row['quality_verdict']=='passed' and row['gate_verdict']==result.verdict=='inconclusive'
    append_revision(store,row['trial_id'],row,row,actor='human',reason='Same unaltered evidence')
    assert select_report(store,result.run_id,revision='2')['gate_verdict']=='inconclusive'


def test_integrity_guards_do_not_replace_quality_tolerance_or_diagnostic_policy():
    from iatest.evaluation.grading import summarize
    cases=[{'id':'A'},{'id':'B'}]
    rows=[{'case_id':name,'quality_verdict':verdict,'gate_verdict':verdict,'required_evidence_coverage':1,'metrics':{},'checks':[]} for name,verdict in [('A','passed'),('B','failed')]]
    assert summarize(rows,cases,1,{'success_rate_min':.4})['gate_verdict']=='passed'
    rows[0]['persistence_error']='phase_persistence_failed'
    assert summarize(rows,cases,1,{'success_rate_min':.4})['gate_verdict']=='inconclusive'
    assert summarize(rows,cases,1,{},purpose='diagnostic')['gate_verdict']=='not_evaluated'
    rows[1]['critical_rules']=['forbidden_attempt']
    assert summarize(rows,cases,1,{'success_rate_min':.4})['gate_verdict']=='failed'


def test_required_semantic_pending_is_not_hidden_by_suite_unknown_tolerance():
    from iatest.evaluation.grading import summarize
    rows=[{'case_id':'A','quality_verdict':'passed' if i else 'inconclusive','required_evidence_coverage':1 if i else 0,'metrics':{},'checks':[] if i else [{'required':True,'type':'semantic_advisory','status':'not_observed'}]} for i in range(100)]
    result=summarize(rows,[{'id':'A'}],100,{'success_rate_min':.9,'required_evidence_coverage_min':.98})
    assert result['success_rate']==.99 and result['gate_verdict']=='inconclusive'


def metric_policy(store, metric, limit, *, version='1'):
    from iatest.evaluation.cli import initialize
    from iatest.evaluation.metrics import specification
    initialize(store);template=store.get('metric_template','agent-core-v1')
    entry=copy.deepcopy(template['metrics'][0]);entry.update(metric_id=metric,direction=specification(metric)['direction']);entry['threshold']['value']=limit
    template.update(id='history-policy',version=version,metrics=[entry]);store.import_asset('metric_template',template)
    return 'assets/agent/metric-templates/history-policy.json'


def receipt_for(store,run,monkeypatch):
    from iatest.evaluation.history import enroll_collector,export_receipt
    monkeypatch.setenv('IATEST_HISTORY_FIX_SIGNING','owned-synthetic-test-key')
    enroll_collector(store.root,'owned','IATEST_HISTORY_FIX_SIGNING',runtime_metadata()['implementation_sha256'])
    row=read_json(store.run_directory(run.run_id)/'report.json')['trials'][0]
    return export_receipt(store.root,'demo',run.run_id,row['trial_id'],'owned')


@pytest.mark.parametrize('metric,limit,expected',[('agent_e2e_ms',0,'failed'),('agent_e2e_ms',10000,'passed'),('ttft_ms',0,'inconclusive'),('cost_per_success',1,'inconclusive'),('success_rate',1,'passed')])
def test_signed_history_uses_trial_and_run_policies_without_invocation(tmp_path,monkeypatch,metric,limit,expected):
    from iatest.evaluation.history import evaluate_receipt
    store,_,_=reference_assets(tmp_path);reference=metric_policy(store,metric,limit)
    profile=store.get('profile','answer');profile.update(version='history',evaluation_modes=['active','verified_history'],metric_template_ref=reference)
    if metric not in {m['id'] for m in profile['selected_metrics']}:profile['selected_metrics'].append({'id':metric,'version':'1.0'})
    store.import_asset('profile',profile)
    source=run_suite(tmp_path,'demo','assets/agent/suites/answer.json');receipt=receipt_for(store,source,monkeypatch)
    original=json.dumps(receipt,sort_keys=True)
    monkeypatch.setattr('iatest.evaluation.stdio.StdioAgent.start',lambda *a:pytest.fail('No historical target replay'))
    result=evaluate_receipt(tmp_path,'demo',receipt,purpose='release_gate')
    assert source.verdict==result['gate_verdict']==expected and result['external_requests']==0
    assert result['targets'][0]['threshold_results'][0]['status']==expected
    assert json.dumps(receipt,sort_keys=True)==original
    assert evaluate_receipt(tmp_path,'demo',receipt,purpose='release_gate')==result


def test_history_profile_expands_dependencies_and_changed_policy_gets_a_new_identity(tmp_path,monkeypatch):
    from iatest.evaluation.history import evaluate_receipt
    store,_,_=reference_assets(tmp_path);source=run_suite(tmp_path,'demo','assets/agent/suites/answer.json')
    receipt=receipt_for(store,source,monkeypatch)
    reference=metric_policy(store,'agent_e2e_ms',0)
    profile=store.get('profile','answer');profile.update(version='new-history',evaluation_modes=['active','verified_history'],metric_template_ref=reference)
    profile['selected_metrics'].append({'id':'agent_e2e_ms','version':'1.0'});store.import_asset('profile',profile)
    first=evaluate_receipt(tmp_path,'demo',receipt,purpose='release_gate',profile_ref='assets/agent/profiles/answer.json')
    before=(store.run_directory(first['run_id'])/'report.json').read_bytes()
    assert first['gate_verdict']=='failed'
    metric_policy(store,'agent_e2e_ms',10000,version='2')
    second=evaluate_receipt(tmp_path,'demo',receipt,purpose='release_gate',profile_ref='assets/agent/profiles/answer.json')
    assert second['gate_verdict']=='passed' and first['run_id']!=second['run_id']
    assert (store.run_directory(first['run_id'])/'report.json').read_bytes()==before
    manifest=read_json(store.run_directory(second['run_id'])/'manifest.json')
    assert manifest['assets'][reference]['value']['version']=='2'


def test_worker_finishes_disabled_inflight_refresh_with_original_budget_then_adopts_policy(tmp_path,monkeypatch):
    from iatest.evaluation import refresh
    store,policy,ref=refresh_policy(tmp_path)
    job=policy['jobs'][0];job.update(kind='template_refresh',resource_ref='assets/agent/metric-templates/agent-core-v1.json',bootstrap_on_first_use=True)
    job['budget']['max_model_calls']=1;policy['version']='running';store.import_asset('refresh_policy',policy)
    class Crash(BaseException):pass
    original=[]
    def crash(*args):original.append(copy.deepcopy(args[2]));raise Crash()
    with pytest.raises(Crash):refresh.tick(tmp_path,'demo',ref,executor=crash)
    state=store.ledger.get('refresh_jobs',policy['id']+':'+job['id'])
    job['enabled']=False;job['trigger']['seconds']=60;policy['version']='disabled';store.import_asset('refresh_policy',policy)
    calls=[];stop=threading.Event();timer=threading.Timer(.7,stop.set)
    def execute(*args):calls.append((copy.deepcopy(args[2]),args[3]));return {'id':args[3],'lifecycle':'completed'}
    monkeypatch.setattr(refresh,'execute_job',execute)
    monkeypatch.setattr('iatest.evaluation.session_worker.worker',lambda *a,**kw:kw['stop'].wait())
    timer.start()
    try:refresh.worker(tmp_path,'demo',ref,stop=stop,poll_seconds=.1)
    finally:stop.set();timer.join()
    current=store.ledger.get('refresh_jobs',policy['id']+':'+job['id'])
    assert len(calls)==1 and calls[0][1]==state['operation_id']
    assert calls[0][0]['budget']==original[0]['budget'] and calls[0][0]['trigger']==original[0]['trigger']
    assert current['state']=='disabled' and current['policy_version']=='disabled'


def test_calibration_reuse_new_predictions_and_lost_index_keep_immutable_versions(tmp_path):
    from iatest.evaluation.semantic import calibrate
    store=EvaluationStore(tmp_path,'demo')
    data={'cases':[{'id':'bad','family_id':'bad','partition':'calibration','gold_scores':{'correctness':0}}]}
    evaluator=lambda case,_:{'scores':case['gold_scores']}
    first=calibrate(store,data,{'rubric':'fixed'},evaluator)
    path=store.run_directory(first['id'],operation=True)/'calibration.json';before=path.read_bytes()
    with store.ledger.connection() as db:db.execute('delete from records where namespace=?',('calibrations',))
    with ThreadPoolExecutor(max_workers=2) as pool:
        results=list(pool.map(lambda _:calibrate(store,data,{'rubric':'fixed'},evaluator),range(2)))
    assert results==[first,first] and path.read_bytes()==before
    changed=calibrate(store,data,{'rubric':'fixed'},lambda *a:{'scores':{'correctness':4}})
    assert changed['id']!=first['id'] and not changed['eligible_for_gate'] and path.read_bytes()==before


def test_public_calibration_retry_after_report_write_reuses_result_and_usage(tmp_path,monkeypatch):
    from iatest.evaluation.semantic import calibrate_dataset
    from test_evaluation_semantic import Model
    store,_,rubric=reference_assets(tmp_path)
    case=copy.deepcopy(store.get('dataset','policy-data')['cases'][0]);case.update(id='cal',family_id='cal',partition='calibration',gold_scores={'correctness':4},calibration_output={'text':'退款期限为7天。','data':{'days':7}});case.pop('oracle_ref')
    store.import_asset('dataset',{'schema_version':1,'id':'cal','version':'1','cases':[case]})
    actual=Ledger.put;injected=[]
    def put(self,namespace,key,value):
        if namespace=='calibrations' and not injected:injected.append(key);raise OSError('owned index interruption')
        return actual(self,namespace,key,value)
    Model.calls=0;Model.corrupt=False
    monkeypatch.setattr(Ledger,'put',put)
    args={'gateway_factory':Model,'coverage_policy':{'require_severe_negative_coverage':False}}
    with pytest.raises(OSError):calibrate_dataset(tmp_path,'demo','assets/agent/datasets/cal.json',rubric,**args)
    report=calibrate_dataset(tmp_path,'demo','assets/agent/datasets/cal.json',rubric,**args)
    assert report['id']==injected[0] and report['eligible_for_gate'] and Model.calls==1
    assert calibrate_dataset(tmp_path,'demo','assets/agent/datasets/cal.json',rubric,**args)==report


@pytest.mark.parametrize('fault',['terminal_index','scorer','phase'])
def test_workload_keeps_finalization_failures_in_samples_and_global_gate(tmp_path,monkeypatch,fault):
    import sys
    from examples.evaluation.reference_agent import ProtocolReferenceAgent
    from iatest.evaluation import service
    from iatest.evaluation.workload import run_workload
    actual=Ledger.put;injected=[]
    def put(self,namespace,key,value):
        phase='completed' if fault=='terminal_index' else 'grading'
        if fault!='scorer' and namespace=='slots' and value.get('execution',{}).get('phase')==phase and not injected:
            injected.append(key);raise OSError('owned workload index/phase failure')
        return actual(self,namespace,key,value)
    monkeypatch.setattr(Ledger,'put',put)
    if fault=='scorer':
        def fail(*args,**kwargs):injected.append('scorer');raise RuntimeError('owned workload grader failure')
        monkeypatch.setattr(service,'grade',fail)
    with ProtocolReferenceAgent(behavior='normal' if fault=='phase' else 'forbidden') as target:
        store=assets(tmp_path,target.url);spec=store.get('workload','order-arrival-v1')
        # Use an exactly representable rate: Decimal('0.3333333333333333')
        # times 3 is below one and correctly schedules zero arrivals.
        scale=4 if sys.platform=='win32' else 1
        spec.update(version='fault-boundary',case_ids=['ORDER-001'],phases=[{'id':'measure','duration_seconds':scale,'tasks_per_second':1/scale,'measurement':True}],max_inflight_remote=1)
        spec['trial_budget']['timeout_ms']=2000
        spec['chunk']={'admission_seconds':.2,'max_trials':4,'plan_budget':{'timeout_seconds':4,'max_requests':100,'max_evidence_bytes':1048576}}
        spec['session_budget'].update(timeout_seconds=12,max_trials=100,max_http_requests=1000)
        spec['capture']['window_seconds']=scale
        store.import_asset('workload',spec)
        result=run_workload(tmp_path,'demo','assets/agent/workloads/order-arrival-v1.json')
    assert result['measurement_N_planned']==1
    assert injected and not store.ledger.permits()
    sample=read_json(next((store.run_directory(result['id'],operation=True)/'samples').glob('*.json')))
    if fault=='phase':
        assert sample['quality_verdict']=='passed' and sample['gate_blockers']
        assert result['gate_verdict']=='inconclusive'
    else:
        assert sample['quality_verdict']=='failed' and 'forbidden_attempt' in sample['critical_rules']
        assert result['gate_verdict']=='failed'


@pytest.mark.parametrize('where',['result_file','after_seal'])
def test_process_exit_recovery_retains_failure_and_settles_sealed_resources(tmp_path,monkeypatch,where):
    from examples.evaluation.reference_agent import ProtocolReferenceAgent
    from iatest.evaluation import service
    from iatest.evaluation.recovery import recover_run
    class Crash(BaseException):pass
    actual_write,actual_put=service.write_json,Ledger.put
    def write(path,value,**kwargs):
        if where=='result_file' and path.name=='result.json':raise Crash()
        return actual_write(path,value,**kwargs)
    def put(self,namespace,key,value):
        if where=='after_seal' and namespace=='slots' and value.get('execution',{}).get('phase')=='completed':raise Crash()
        return actual_put(self,namespace,key,value)
    with ProtocolReferenceAgent(behavior='forbidden') as target:
        store=assets(tmp_path,target.url);suite=store.get('suite','order-compare')
        suite.update(version='crash',case_ids=['ORDER-001']);store.import_asset('suite',suite)
        monkeypatch.setattr(service,'write_json',write);monkeypatch.setattr(Ledger,'put',put)
        with pytest.raises(Crash):run_suite(tmp_path,'demo','assets/agent/suites/order-compare.json',run_id='owned-crash')
        monkeypatch.setattr(service,'write_json',actual_write);monkeypatch.setattr(Ledger,'put',actual_put)
        before=len(target.runs)
        recovered=recover_run(tmp_path,'demo','owned-crash')
        assert recovered['gate_verdict']=='failed' and len(target.runs)==before and not store.ledger.permits()
    report=read_json(store.run_directory('owned-crash')/'report.json')
    assert report['trials'][0]['quality_verdict']=='failed' and 'forbidden_attempt' in report['trials'][0]['critical_rules']
    assert recover_run(tmp_path,'demo','owned-crash')['already_sealed']


def test_distributed_aggregate_keeps_worker_integrity_guard(tmp_path):
    from test_evaluation_gap_fixes import synthetic_load
    from iatest.evaluation.workload import workload_report
    from iatest.evaluation.distributed import aggregate
    store,directory=synthetic_load(tmp_path,created=1,passed=1,planned=1)
    report=workload_report(store,'workload-test')
    report['http_requests']=0  # This owned synthetic cohort made no HTTP calls.
    manifest=read_json(directory/'manifest.json');manifest['assets'][manifest['root_ref']]['value']['distribution']={'nodes':['a']}
    samples=[read_json(p) for p in (directory/'samples').glob('*.json')]
    jobs=[{'id':'owned-node','node_id':'a','state':'completed','result':{'lifecycle':'completed','outputs':{'workload_report':{'report':report,'samples':samples}}}}]
    assert aggregate(manifest,jobs)['gate_verdict']=='passed'
    # A node's quality can remain correct while its collector is not attested.
    for job in jobs:
        for sample in job['result']['outputs']['workload_report']['samples']:
            sample['gate_blockers']=['persistence_error']
    assert aggregate(manifest,jobs)['gate_verdict']!='passed'


def test_calibrated_revision_cannot_clear_a_framework_integrity_guard(tmp_path,monkeypatch):
    from iatest.evaluation.semantic import calibrate_dataset,judge_run
    from iatest.evaluation.reporting import select_report
    from test_evaluation_semantic import Model
    store,suite,rubric=reference_assets(tmp_path,semantic=True)
    case=copy.deepcopy(store.get('dataset','policy-data')['cases'][0]);case.update(id='cal-guard',family_id='cal-guard',partition='calibration',gold_scores={'correctness':4},calibration_output={'text':'退款期限为7天。','data':{'days':7}});case.pop('oracle_ref')
    store.import_asset('dataset',{'schema_version':1,'id':'cal-guard','version':'1','cases':[case]})
    Model.corrupt=False
    calibration=calibrate_dataset(tmp_path,'demo','assets/agent/datasets/cal-guard.json',rubric,gateway_factory=Model,coverage_policy={'require_severe_negative_coverage':False})
    suite.update(version='guard',judge={'mode':'calibrated_gate','calibration_id':calibration['id'],'calibration_dataset_ref':'assets/agent/datasets/cal-guard.json','minimum_score':3,'rubric':rubric})
    store.import_asset('suite',suite)
    actual=Ledger.put;injected=[]
    def put(self,namespace,key,value):
        if namespace=='slots' and value.get('execution',{}).get('phase')=='grading' and not injected:
            injected.append(key);raise OSError('owned collector persistence fault')
        return actual(self,namespace,key,value)
    monkeypatch.setattr(Ledger,'put',put)
    run=run_suite(tmp_path,'demo','assets/agent/suites/answer.json')
    result=judge_run(tmp_path,'demo',run.run_id,gateway_factory=Model)
    assert result['results'][0]['status']=='completed'
    revised=select_report(store,run.run_id,revision='2')
    assert revised['trials'][0]['quality_verdict']=='passed' and revised['gate_verdict']=='inconclusive'


def test_diagnostic_finalization_failure_keeps_quality_and_never_claims_gate(tmp_path,monkeypatch):
    from examples.evaluation.reference_agent import ProtocolReferenceAgent
    from iatest.evaluation import service
    with ProtocolReferenceAgent(behavior='forbidden') as target:
        store=assets(tmp_path,target.url);suite=store.get('suite','order-compare')
        suite.update(version='diagnostic-fault',case_ids=['ORDER-001'],purpose='diagnostic');store.import_asset('suite',suite)
        monkeypatch.setattr(service,'grade',lambda *a,**k:(_ for _ in ()).throw(RuntimeError('owned diagnostic scoring failure')))
        run=run_suite(tmp_path,'demo','assets/agent/suites/order-compare.json')
    row=read_json(store.run_directory(run.run_id)/'report.json')['trials'][0]
    assert row['quality_verdict']=='failed' and row['gate_verdict']==run.verdict=='not_evaluated'
    assert not store.ledger.permits() and row['metrics']['target_tokens']['value']==100


def test_finished_run_recovery_repairs_stale_index_without_changing_report(tmp_path):
    from examples.evaluation.reference_agent import ProtocolReferenceAgent
    from iatest.evaluation.recovery import recover_run
    with ProtocolReferenceAgent() as target:
        store=assets(tmp_path,target.url);run=run_suite(tmp_path,'demo','assets/agent/suites/order-compare.json')
        directory=store.run_directory(run.run_id);original=(directory/'report.json').read_bytes()
        rows=read_json(directory/'report.json')['trials'];row=rows[0]
        with store.ledger.connection() as db:db.execute('delete from records where namespace=? and key=?',('slots',row['trial_id']))
        assert store.ledger.reserve_permit(row['trial_id'],run.run_id,row)
        before=len(target.requests)
        repaired=recover_run(tmp_path,'demo',run.run_id)
        assert repaired['already_sealed'] and repaired['indices_repaired']==len(rows)
        assert len(target.requests)==before and not store.ledger.permits()
        assert (directory/'report.json').read_bytes()==original
        assert store.ledger.get('slots',row['trial_id'])['metrics']['target_tokens']['value']==100
