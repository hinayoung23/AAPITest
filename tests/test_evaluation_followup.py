"""Executable counterexamples for template policies and window boundaries."""
import copy
from datetime import datetime, UTC, timedelta

import pytest

from iatest.evaluation.cli import initialize
from iatest.evaluation.contracts import digest, validate_asset
from iatest.evaluation.storage import EvaluationStore, read_json, write_json
from iatest.evaluation.workload import workload_report, phase_arrivals
from test_evaluation_gap_fixes import synthetic_load


def windows(root, *, width=.05, closed=False, policy=None):
    store, directory = synthetic_load(root, created=20, passed=20, planned=20)
    manifest = read_json(directory/'manifest.json', 67108864)
    spec = manifest['assets'][manifest['root_ref']]['value']
    spec['capture']['window_seconds'] = width
    if policy: spec['window_gates'] = policy
    if closed:
        spec['mode'] = 'closed_loop'; spec['phases'][0].pop('tasks_per_second'); spec['phases'][0]['users'] = 1
    manifest['assets'][manifest['root_ref']]['sha256'] = digest(spec)
    write_json(directory/'manifest.json', manifest)
    state = store.ledger.get('workloads', 'workload-test'); start = datetime(2026, 11, 17, tzinfo=UTC)
    state.update(chunks=['window-chunk'], measurement_intervals=[{'phase_id':'measure','start_at':start.isoformat(),'end_at':(start+timedelta(seconds=1)).isoformat()}])
    store.ledger.put('workloads', 'workload-test', state)
    for i in range(20):
        offset = (.75 if i==19 else i/100) if closed else i/20
        trial = 'trial-'+str(i); sample = read_json(directory/'samples'/(trial+'.json'))
        sample.update(completed_at=(start+timedelta(seconds=offset+.001)).isoformat(), latency_ms=1, quality_verdict='failed' if i==19 else 'passed')
        write_json(directory/'samples'/(trial+'.json'), sample)
        admission = {'trial_id':trial,'phase_id':'measure','measurement':True,'offered_at':(start+timedelta(seconds=offset)).isoformat(),'scheduled_offset_seconds':offset}
        if policy:
            from iatest.evaluation.window_policy import membership
            admission['policy_window'] = membership(spec, spec['phases'][0], offset, offset)
        write_json(directory/'offers'/(str(i)+'.json'), admission)
        write_json(store.run_directory('window-chunk')/'admissions'/(str(i)+'.json'), admission)
    return store, directory


@pytest.mark.parametrize('width', [.01,.03,.04,.05,.1,.15,.2,.3,.333])
def test_decimal_windows_conserve_arrival_membership_and_completions(tmp_path, width):
    store, _ = windows(tmp_path, width=width)
    report = workload_report(store, 'workload-test')
    assert sum(w['cohort']['planned'] for w in report['windows']) == 20
    assert sum(w['cohort']['assessed'] for w in report['windows']) == 20
    assert sum(w['completed'] for w in report['windows']) == 20
    assert report['window_passed_completed'] == 19
    assert report['drain_passed_completed'] == 0


def test_decimal_arrival_totals_and_stripes_use_the_same_grid():
    from iatest.evaluation.schedule import arrival_total, arrival_bounds, striped_count
    phase = {'duration_seconds':.58,'tasks_per_second':100}
    assert arrival_total(phase) == 58
    assert phase_arrivals({}, phase) == 58
    assert sum(phase_arrivals({'distribution_slice':{'node_index':i,'node_count':3}},phase) for i in range(3)) == 58
    assert arrival_bounds({'duration_seconds':1,'tasks_per_second':20}, '.1', '.15') == (2,3)
    assert sum(striped_count({'distribution_slice':{'node_index':i,'node_count':3}}, 2, 3) for i in range(3)) == 1


def distributed_case(store):
    from iatest.evaluation.distributed import aggregate
    manifest = store.freeze('assets/agent/workloads/order-arrival-v1.json')
    spec = manifest['assets'][manifest['root_ref']]['value']
    spec.update(distribution={'nodes':['a','b']}, phases=[{'id':'measure','duration_seconds':1,'tasks_per_second':10,'measurement':True}])
    samples = [{'trial_id':'failed-'+str(i),'case_id':'ORDER-001','measurement':True,'quality_verdict':'failed','remote_status':'completed','required_evidence_coverage':1,'critical_rules':[],'latency_ms':1,'reason_code':None} for i in range(2)]
    report = {'id':'child-a','lifecycle':'completed','trials_created':2,'cohort_samples':2,'measurement_N_created':2,'N_offered':2,'dropped_local':0,'phase_counts':{'measure':{'offered':2,'created':2,'dropped_local':0}},'critical_metric_unknown':0,'measurement_coverage':1,'measurement_seconds':1,'window_passed_completed':0,'pending_remote':0,'http_requests':2,'windows':[],'interrupted':False,'monitoring_gap_seconds':0}
    jobs = [{'id':'job-a','node_id':'a','state':'completed','result':{'lifecycle':'completed','outputs':{'workload_report':{'report':report,'samples':samples}}}}]
    return manifest, jobs


def test_missing_node_preserves_a_definite_global_quality_failure(tmp_path):
    from iatest.evaluation.distributed import aggregate
    store = EvaluationStore(tmp_path, 'demo'); initialize(store)
    manifest, jobs = distributed_case(store)
    report = aggregate(manifest, jobs)
    assert report['cohort']['upper'] == .8 and report['gate_verdict'] == 'failed'
    manifest['assets'][manifest['root_ref']]['value']['gates']['min_cohort_success_rate'] = .7
    manifest['assets'][manifest['root_ref']]['value'].pop('metric_template_ref', None)
    assert aggregate(manifest, jobs)['gate_verdict'] == 'inconclusive'
    spec = manifest['assets'][manifest['root_ref']]['value']; spec['mode'] = 'closed_loop'
    spec['phases'][0].pop('tasks_per_second'); spec['phases'][0]['users'] = 1
    assert aggregate(manifest, jobs)['gate_verdict'] == 'inconclusive'


def test_compiled_profile_carries_threshold_and_pinned_template(tmp_path):
    from iatest.evaluation.design import compile_profile
    store = EvaluationStore(tmp_path, 'demo'); initialize(store)
    template = store.get('metric_template','agent-core-v1')
    template['metrics'][0]['threshold']['value'] = .99
    profile, _ = compile_profile(template, store.get('target','order-A'), fixture=store.get('fixture','order-shop-v1'))
    assert profile['metric_thresholds'][0]['value'] == .99
    assert profile['dependency_pins'][profile['metric_template_ref']] == digest(template)
    validate_asset('profile', profile)


@pytest.mark.parametrize('threshold,suite_min,expected', [(.4,.4,'passed'),(.9,.4,'failed'),(.4,.9,'failed')])
def test_frozen_template_threshold_changes_real_suite_gate(tmp_path, threshold, suite_min, expected):
    from test_evaluation_delivery import reference_assets
    from test_evaluation_gap_fixes import fixed_regression
    from iatest.evaluation.service import run_suite
    store, _, _ = reference_assets(tmp_path); initialize(store)
    ref = fixed_regression(store)
    suite = store.resolve(ref)[1]; suite.update(version='release',purpose='release_gate',gates={'success_rate_min':suite_min})
    store.import_asset('suite',suite)
    template = store.get('metric_template','agent-core-v1'); template['version']='limit-'+str(threshold)
    template['metrics'][0]['threshold']['value'] = threshold
    store.import_asset('metric_template',template)
    result = run_suite(tmp_path,'demo',ref)
    assert result.verdict == expected
    summary = result.metrics['targets'][0]
    assert summary['success_rate'] == .5
    assert summary['threshold_results'][0]['value'] == threshold
    from iatest.evaluation.semantic import append_revision
    from iatest.evaluation.reporting import select_report
    report=read_json(store.run_directory(result.run_id)/'report.json')
    for row in report['trials']:
        append_revision(store,row['trial_id'],row,row,actor='human',reason='Same frozen evidence')
    revised=select_report(store,result.run_id,revision='2')
    assert revised['gate_verdict']==expected
    assert revised['targets'][0]['threshold_results'][0]['value']==threshold


def test_threshold_bounds_and_missing_values_never_weaken_known_failures():
    from iatest.evaluation.thresholds import evaluate_threshold, combine_gate
    rule = {'metric_id':'success_rate','version':'1.0','direction':'higher_is_better','value':.9}
    assert evaluate_threshold(rule, {'lower':.2,'upper':.8})['status']=='failed'
    assert evaluate_threshold(rule, {'lower':.8,'upper':1})['status']=='inconclusive'
    assert evaluate_threshold(rule, {'lower':.95,'upper':1})['status']=='passed'
    assert evaluate_threshold(rule, None)['status']=='inconclusive'
    assert combine_gate('failed',[{'status':'inconclusive'}],purpose='release_gate')=='failed'
    assert combine_gate('passed',[{'status':'failed'}],purpose='diagnostic')=='not_evaluated'


@pytest.mark.parametrize('allowed,expected', [(0,'failed'),(1,'passed')])
def test_window_quality_gate_is_independent_of_overall_quality(tmp_path, allowed, expected):
    store, _ = windows(tmp_path, width=.5, closed=True, policy={'min_cohort_success_rate':.9,'max_consecutive_bad_windows':allowed})
    report = workload_report(store,'workload-test')
    assert report['cohort_success_rate'] == .95
    assert report['window_gate_results']['windows'][-1]['cohort']['lower'] == 0
    assert report['window_gate_results']['verdict'] == expected
    assert report['gate_verdict'] == expected


def test_window_latency_failure_bounds_preserve_pending_and_missing_samples():
    from iatest.evaluation import window_policy
    spec={'mode':'closed_loop','capture':{'window_seconds':1},'phases':[{'id':'p','duration_seconds':1,'measurement':True,'users':1}],'window_gates':{'max_p95_completed_ms':10}}
    rows=window_policy.new_windows(spec)
    for _ in range(20): window_policy.admit(rows,spec,'p:0')
    slow={'quality_verdict':'passed','remote_status':'completed','latency_ms':20,'required_evidence_coverage':1}
    fast={**slow,'latency_ms':1}
    window_policy.complete(rows,spec,'p:0',slow)
    state={'phase_index':1,'phase_elapsed':0}
    assert window_policy.assess(rows,spec,state)['verdict']=='inconclusive'
    for _ in range(19): window_policy.complete(rows,spec,'p:0',fast)
    assert window_policy.assess(rows,spec,state)['verdict']=='passed'
    rows['p:0']['slow']=2
    assert window_policy.assess(rows,spec,state)['verdict']=='failed'
    rows['p:0'].update(slow=0,latency_known=0)
    assert window_policy.assess(rows,spec,state)['verdict']=='inconclusive'


def test_unknown_window_does_not_invent_a_contiguous_failure_streak():
    from iatest.evaluation import window_policy
    spec={'mode':'open_loop','capture':{'window_seconds':1},'phases':[{'id':'p','duration_seconds':3,'measurement':True,'tasks_per_second':1}],'window_gates':{'min_cohort_success_rate':1,'max_consecutive_bad_windows':1}}
    rows=window_policy.new_windows(spec)
    bad={'quality_verdict':'failed','remote_status':'completed','latency_ms':1}
    for key in ('p:0','p:2'):
        window_policy.admit(rows,spec,key);window_policy.complete(rows,spec,key,bad)
    result=window_policy.assess(rows,spec,{'phase_index':1})
    assert result['verdict']=='inconclusive' and result['max_consecutive_bad_windows']==1
    window_policy.admit(rows,spec,'p:1');window_policy.complete(rows,spec,'p:1',bad)
    assert window_policy.assess(rows,spec,{'phase_index':1})['verdict']=='failed'


def test_window_gate_stops_live_admissions_and_drains_resources(tmp_path):
    from test_evaluation_delivery import reference_assets
    from iatest.evaluation.workload import run_workload
    store,_,_=reference_assets(tmp_path);initialize(store)
    oracle=store.get('oracle','policy-case');oracle['version']='fail-control';oracle['graders'][0]['assertions'][0]['expected']=8;store.import_asset('oracle',oracle)
    spec=store.get('workload','order-arrival-v1')
    spec.update(version='live-window',mode='closed_loop',dataset_ref='assets/agent/datasets/policy-data.json',target_refs=['assets/agent/targets/answer.json'],case_ids=['policy-case'],phases=[{'id':'measure','measurement':True,'duration_seconds':1.5,'users':1}],max_inflight_remote=1,think_seconds=0,window_gates={'min_cohort_success_rate':1})
    spec.pop('metric_template_ref',None);spec['capture']['window_seconds']=.1;spec['trial_budget']['timeout_ms']=1000
    spec['session_budget'].update(timeout_seconds=10,max_trials=100,max_http_requests=1000);spec['gates']['min_cohort_success_rate']=0
    store.import_asset('workload',spec)
    report=run_workload(tmp_path,'demo','assets/agent/workloads/order-arrival-v1.json')
    assert report['stop_reason']=='window_gate_violation'
    assert report['phase_elapsed']<1.5 and report['trials_created']<20
    assert report['window_gate_results']['verdict']=='failed' and report['gate_verdict']=='failed'
    assert store.ledger.permits()==[]


def test_window_policy_rebuild_is_idempotent_and_rejects_missing_identity():
    from iatest.evaluation import window_policy
    spec={'mode':'closed_loop','capture':{'window_seconds':1},'phases':[{'id':'p','duration_seconds':1,'measurement':True,'users':1}],'window_gates':{'min_cohort_success_rate':1}}
    admission={'trial_id':'t','measurement':True,'policy_window':'p:0'}
    sample={'trial_id':'t','quality_verdict':'failed','remote_status':'completed','latency_ms':1}
    a=window_policy.rebuild(spec,[admission],[sample]);b=window_policy.rebuild(spec,[admission],[sample])
    assert a==b and a['p:0']['failed']==a['p:0']['planned']==1
    with pytest.raises(ValueError,match='identity'):window_policy.rebuild(spec,[{'trial_id':'t','measurement':True}],[sample])


@pytest.mark.parametrize('policy',[{}, {'max_consecutive_bad_windows':1}, {'min_cohort_success_rate':True}, {'max_p95_completed_ms':-1}, {'min_cohort_success_rate':.9,'unknown':True}])
def test_window_policy_rejects_empty_or_invalid_contract(tmp_path,policy):
    store=EvaluationStore(tmp_path,'demo');initialize(store)
    spec=store.get('workload','order-arrival-v1');spec['window_gates']=policy
    with pytest.raises(ValueError):validate_asset('workload',spec)


def test_semantic_threshold_cannot_promote_an_advisory_model_to_release_gate(tmp_path):
    from test_evaluation_delivery import reference_assets
    from iatest.evaluation.service import preflight
    store,suite,_=reference_assets(tmp_path);initialize(store)
    template=store.get('metric_template','agent-core-v1');template.update(version='semantic-threshold',metrics=[{**template['metrics'][0],'metric_id':'correctness','threshold':{**template['metrics'][0]['threshold'],'value':.9}}]);store.import_asset('metric_template',template)
    profile=store.get('profile','answer');profile.update(version='semantic-threshold',selected_metrics=[{'id':'correctness','version':'1.0'}]);store.import_asset('profile',profile)
    suite.update(version='semantic-threshold',metric_template_ref='assets/agent/metric-templates/agent-core-v1.json');store.import_asset('suite',suite)
    with pytest.raises(ValueError,match='calibrated'):preflight(store.freeze('assets/agent/suites/answer.json'))


def test_profile_threshold_projection_cannot_be_weakened(tmp_path):
    from test_evaluation_delivery import reference_assets
    from iatest.evaluation.service import preflight
    from iatest.evaluation.thresholds import project_thresholds
    store,_,_=reference_assets(tmp_path);initialize(store)
    template=store.get('metric_template','agent-core-v1')
    profile=store.get('profile','answer');profile.update(version='tampered-policy',metric_template_ref='assets/agent/metric-templates/agent-core-v1.json',metric_thresholds=project_thresholds(template,['success_rate']))
    profile['metric_thresholds'][0]['value']=.1
    store.import_asset('profile',profile)
    with pytest.raises(ValueError,match='projection differs'):preflight(store.freeze('assets/agent/suites/answer.json'))


def test_missing_node_cannot_erase_a_proven_per_node_window_violation(tmp_path):
    from iatest.evaluation.distributed import aggregate
    store=EvaluationStore(tmp_path,'demo');initialize(store)
    manifest,jobs=distributed_case(store)
    spec=manifest['assets'][manifest['root_ref']]['value'];spec.pop('metric_template_ref',None);spec['gates']['min_cohort_success_rate']=.1
    spec['window_gates']={'min_cohort_success_rate':1}
    jobs[0]['result']['outputs']['workload_report']['report']['window_gate_results']={'verdict':'failed'}
    assert aggregate(manifest,jobs)['gate_verdict']=='failed'
    with pytest.raises(ValueError,match='node identities'):aggregate(manifest,[jobs[0],copy.deepcopy(jobs[0])])
    jobs[0]['node_id']='unexpected'
    with pytest.raises(ValueError,match='node identities'):aggregate(manifest,jobs)


@pytest.mark.parametrize('command', [['preflight','missing'],['run','missing','--offline'],['workload','wait','missing']])
def test_cli_configuration_errors_have_one_exit_code(tmp_path,monkeypatch,command):
    from typer.testing import CliRunner
    from iatest.evaluation import cli
    store=EvaluationStore(tmp_path,'demo')
    monkeypatch.setattr(cli,'workspace',lambda project:store)
    result=CliRunner().invoke(cli.app,command)
    assert result.exit_code==3, result.output
    assert 'environment_error' in result.output


def test_decimal_grids_conserve_membership_across_rates_and_partial_windows():
    from iatest.evaluation.schedule import arrival_total, arrival_bounds, window_intervals, scheduled_index
    for duration in (.01,.07,.29,.58,1.1):
        for rate in (.001,.3,1,3,7.5,20,100):
            phase={'duration_seconds':duration,'tasks_per_second':rate}
            for width in (.01,.03,.05,.1,.333):
                bounds=[arrival_bounds(phase,lo,hi) for _,lo,hi in window_intervals(duration,width)]
                assert sum(hi-lo for lo,hi in bounds)==arrival_total(phase)
                for index in range(arrival_total(phase)):
                    recovered=scheduled_index(phase,index/rate)
                    assert recovered==index
                    assert sum(lo<=recovered<hi for lo,hi in bounds)==1


def test_window_policy_minimum_samples_does_not_become_a_false_quality_failure():
    from iatest.evaluation import window_policy
    spec={'mode':'closed_loop','capture':{'window_seconds':1},'phases':[{'id':'p','duration_seconds':1,'measurement':True,'users':1}],'window_gates':{'min_cohort_success_rate':1,'min_samples':2}}
    rows=window_policy.new_windows(spec);window_policy.admit(rows,spec,'p:0')
    window_policy.complete(rows,spec,'p:0',{'quality_verdict':'failed','remote_status':'completed','latency_ms':1})
    result=window_policy.assess(rows,spec,{'phase_index':1})
    assert result['verdict']=='inconclusive' and result['windows'][0]['reasons']==['insufficient_samples']
