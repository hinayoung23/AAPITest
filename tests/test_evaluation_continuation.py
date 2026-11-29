import threading
from datetime import UTC, datetime

import pytest

from iatest.evaluation.cli import initialize
from iatest.evaluation.storage import EvaluationStore, now


def test_measurement_health_is_independent_of_arrival_attainment(tmp_path):
    from test_evaluation_gap_fixes import synthetic_load
    from iatest.evaluation.workload import workload_report
    store, _ = synthetic_load(tmp_path)
    state = store.ledger.get('workloads', 'workload-test')
    state['N_offered'] = 1; state['phase_counts']['measure']['offered'] = 1
    state['phase_counts']['measure']['dropped_local'] = 0
    store.ledger.put('workloads', 'workload-test', state)
    report = workload_report(store, 'workload-test')
    assert report['measurement_coverage'] == 1
    assert report['arrival_coverage'] == .1
    metrics = {m['metric_id']: m for m in report['metric_results']}
    assert metrics['measurement_coverage']['raw_value'] == 1
    assert metrics['arrival_coverage']['raw_value'] == .1
    assert report['gate_verdict'] == 'inconclusive'


def test_judging_runs_while_all_session_workers_are_busy(tmp_path, monkeypatch):
    from iatest.evaluation import session_worker
    store = EvaluationStore(tmp_path, 'demo')
    stop, occupied, judged, release = (threading.Event() for _ in range(4))
    store.ledger.put('session_jobs', 'long-session', {'id': 'long-session', 'status': 'queued', 'submitted_at': now()})
    store.ledger.put('judge_jobs', 'completed-chunk', {'id': 'completed-chunk', 'status': 'queued', 'submitted_at': now()})
    def execute_session(*args):
        occupied.set(); release.wait(5)
        store.ledger.put('session_jobs', 'long-session', {'id': 'long-session', 'status': 'completed'})
    def execute_judge(*args):
        assert occupied.wait(2)
        judged.set()
        store.ledger.put('judge_jobs', 'completed-chunk', {'id': 'completed-chunk', 'status': 'completed'})
    monkeypatch.setattr(session_worker, 'execute_session', execute_session)
    monkeypatch.setattr(session_worker, 'execute_judge', execute_judge)
    thread = threading.Thread(target=session_worker.worker, args=(tmp_path, 'demo'), kwargs={'stop': stop, 'max_sessions': 1, 'poll_seconds': .1})
    thread.start()
    try:
        assert occupied.wait(2)
        assert judged.wait(2), 'judge work was starved behind the long session'
        assert not release.is_set()
    finally:
        stop.set(); release.set(); thread.join(5)
    assert not thread.is_alive()


def test_periodic_source_watch_cannot_block_standards_research(tmp_path, monkeypatch):
    from iatest.evaluation import refresh
    store = EvaluationStore(tmp_path, 'demo'); initialize(store)
    policy = store.get('refresh_policy', 'agent-refresh-v1')
    policy.update(version='independent-queues', jobs=policy['jobs'][:2])
    store.import_asset('refresh_policy', policy)
    stop, watch_started, research_started, release = (threading.Event() for _ in range(4))
    def execute(root, project, job, operation):
        if job['kind'] == 'source_watch':
            watch_started.set(); release.wait(5)
        else:
            assert watch_started.wait(2)
            research_started.set()
        return {'id': operation, 'state': 'completed'}
    monkeypatch.setattr(refresh, 'execute_job', execute)
    thread = threading.Thread(target=refresh.worker, args=(tmp_path, 'demo', 'assets/agent/refresh-policies/agent-refresh-v1.json'), kwargs={'stop': stop, 'poll_seconds': .1})
    thread.start()
    try:
        assert watch_started.wait(2)
        assert research_started.wait(2), 'research was serialized behind source-watch'
    finally:
        stop.set(); release.set(); thread.join(5)
    assert not thread.is_alive()
    assert all(r.get('last_success_at') for r in store.ledger.list('refresh_jobs'))


def test_completed_business_cannot_publish_pass_with_unreleased_resources(tmp_path, monkeypatch):
    from test_evaluation_delivery import reference_assets
    from iatest.evaluation.service import run_suite
    from iatest.evaluation.stdio import StdioAgent
    from iatest.evaluation.control import EvaluationError
    from iatest.evaluation.storage import read_json
    store, _, _ = reference_assets(tmp_path)
    def cleanup(adapter): raise EvaluationError('cleanup_failed', 'Synthetic cleanup outage', 'harness')
    original_close=StdioAgent.close
    def unconfirmed_close(adapter):
        original_close(adapter)
        return False
    monkeypatch.setattr(StdioAgent, 'cleanup_session', cleanup)
    monkeypatch.setattr(StdioAgent, 'close', unconfirmed_close)
    result = run_suite(tmp_path, 'demo', 'assets/agent/suites/answer.json')
    trial = read_json(store.run_directory(result.run_id)/'report.json')['trials'][0]
    assert trial['quality_verdict'] == 'passed'
    assert trial['resource_status'] == 'cleanup_failed'
    assert trial['gate_verdict'] == result.verdict == 'inconclusive'
    assert result.metrics['targets'][0]['pending_resources'] == 1


@pytest.mark.parametrize('error', [b'Error: No such object: iatest-owned', b'error: no such object: iatest-owned'])
def test_container_reconciliation_uses_pinned_daemon_and_never_signals_reused_pid(tmp_path, monkeypatch, error):
    import socket, subprocess
    from iatest.evaluation import stdio
    store=EvaluationStore(tmp_path,'demo')
    monkeypatch.setattr(stdio.shutil, 'which', lambda name: '/trusted/docker')
    monkeypatch.setattr(stdio, 'process_stamp', lambda pid: 'new-process-epoch')
    monkeypatch.setenv('DOCKER_HOST', 'tcp://unrelated.invalid:2375')
    monkeypatch.setenv('DOCKER_CONTEXT', 'unrelated-context')
    monkeypatch.setattr(stdio.os, 'killpg', lambda *args: pytest.fail('unrelated reused PID was signalled'), raising=False)
    commands=[]
    def run(command, **kwargs):
        commands.append(command)
        assert command[:3] == ['/trusted/docker','--host','unix:///pinned/docker.sock']
        assert not (stdio.DOCKER_CONTROL_ENV & set(kwargs['env']))
        return subprocess.CompletedProcess(command,1,b'',error)
    monkeypatch.setattr(stdio.subprocess,'run',run)
    store.ledger.put('process_handles','trial-owned',{'trial_id':'trial-owned','pid':123,'start_stamp':'original-epoch','host':socket.gethostname(),'isolation':'container','container_name':'iatest-owned','docker_host':'unix:///pinned/docker.sock'})
    result=stdio.reconcile_process(store,'trial-owned')
    assert result['resource_status']=='released' and commands


def test_container_reconciliation_refuses_legacy_unbound_daemon(tmp_path, monkeypatch):
    import socket
    from iatest.evaluation import stdio
    store=EvaluationStore(tmp_path,'demo')
    monkeypatch.setattr(stdio.shutil,'which',lambda name:'/trusted/docker')
    monkeypatch.setattr(stdio,'process_stamp',lambda pid:None)
    monkeypatch.setattr(stdio.os,'killpg',lambda *args: (_ for _ in ()).throw(ProcessLookupError()),raising=False)
    store.ledger.put('process_handles','legacy',{'trial_id':'legacy','pid':123,'start_stamp':'epoch','host':socket.gethostname(),'isolation':'container','container_name':'legacy-container'})
    with pytest.raises(ValueError,match='pinned local Docker endpoint'):
        stdio.reconcile_process(store,'legacy')


def test_container_auto_removal_is_confirmed_by_daemon_not_client_exit(monkeypatch):
    import subprocess
    from iatest.evaluation import stdio
    monkeypatch.setattr(stdio.shutil,'which',lambda name:'/trusted/docker')
    responses=[subprocess.CompletedProcess([],1,b'',b'removal is already in progress'),subprocess.CompletedProcess([],1,b'',b'error: no such object: owned')]
    monkeypatch.setattr(stdio.subprocess,'run',lambda *a,**kw:responses.pop(0))
    assert stdio.remove_container('unix:///pinned/docker.sock','owned')
    assert not responses


def test_unreachable_docker_never_means_container_deleted(monkeypatch):
    import subprocess
    from iatest.evaluation import stdio
    monkeypatch.setattr(stdio.shutil,'which',lambda name:'/trusted/docker')
    monkeypatch.setattr(stdio.subprocess,'run',lambda *a,**kw:subprocess.CompletedProcess([],1,b'',b'cannot connect: no such file or directory'))
    assert not stdio.remove_container('unix:///pinned/docker.sock','owned')


def test_calibrated_revision_cannot_erase_unreleased_resource_gate():
    from iatest.evaluation.semantic import apply_semantic_checks
    checks=[{'id':name,'dimension':'answer','weight':1,'required':True,'hard':name=='fact','status':'passed' if name=='fact' else 'pending'} for name in ('fact','semantic')]
    previous={'checks':checks,'metrics':{},'scores':{},'metric_results':[],'execution':{'remote_status':'completed'},'quality_verdict':'inconclusive','gate_verdict':'inconclusive','resource_status':'cleanup_failed'}
    oracle={'graders':[{'id':'fact','type':'output_assertion'},{'id':'semantic','type':'semantic_advisory'}]}
    profile={'dimension_weights':{'answer':1},'selected_metrics':[]}
    judged={'advisory_status':'completed','Q_semantic':100,'metric_results':[],'scores':{'correctness':4},'model_snapshot':{},'view':{'source_path':'judge-view.json'}}
    grade=apply_semantic_checks(previous,oracle,profile,judged,{'mode':'calibrated_gate','minimum_score':3,'calibration_id':'fixed'},purpose='release_gate')
    assert grade['quality_verdict']=='passed'
    assert grade['resource_status']=='cleanup_failed' and grade['gate_verdict']=='inconclusive'


@pytest.mark.parametrize('mono,wall_seconds,reason', [(5,5,'controller_stall'),(.1,5,'clock_discontinuity')])
def test_live_controller_gap_is_not_healthy_time_or_replayed_arrivals(mono, wall_seconds, reason):
    from datetime import timedelta
    from iatest.evaluation.workload import advance_clock
    start=datetime(2026,11,17,tzinfo=UTC)
    phase={'id':'measure','duration_seconds':10,'measurement':True,'tasks_per_second':10}
    spec={'mode':'open_loop','capture':{'max_controller_gap_seconds':2}}
    state={'_tick':100,'_wall_tick':start.isoformat(),'phase_elapsed':0,'phase_offered':1,'schedule_missed':0,'measurement_seconds':0,'covered_seconds':0,'monitoring_gap_seconds':0}
    event=advance_clock(state,spec,phase,100+mono,start+timedelta(seconds=wall_seconds))
    assert event['reason']==reason
    assert state['measurement_seconds']==5 and state['covered_seconds']==0
    assert state['monitoring_gap_seconds']==5
    assert state['phase_offered']==51 and state['schedule_missed']==50
    assert event['missed_arrivals']=={'from':1,'to_exclusive':51}


def test_controller_time_is_clipped_at_planned_phase_end():
    from datetime import timedelta
    from iatest.evaluation.workload import advance_clock
    start=datetime(2026,11,17,tzinfo=UTC)
    phase={'id':'measure','duration_seconds':1,'measurement':True,'users':1}
    state={'_tick':100,'_wall_tick':start.isoformat(),'phase_elapsed':.9,'measurement_seconds':.9,'covered_seconds':.9,'monitoring_gap_seconds':0}
    advance_clock(state,{'mode':'closed_loop','capture':{}},phase,100.5,start+timedelta(seconds=.5))
    assert state['measurement_seconds']==pytest.approx(1)
    assert state['covered_seconds']==pytest.approx(1)


def test_regressed_wall_clock_does_not_crash_workload_report(tmp_path):
    from test_evaluation_gap_fixes import synthetic_load
    from iatest.evaluation.workload import workload_report
    from iatest.evaluation.storage import read_json, write_json
    store,directory=synthetic_load(tmp_path,created=1,passed=1,planned=1)
    path=directory/'samples/trial-0.json';row=read_json(path)
    row.update(invoked_at='2026-11-17T00:00:02+00:00',invocation_observed_until='2026-11-17T00:00:01+00:00')
    write_json(path,row)
    report=workload_report(store,'workload-test')
    assert report['observed_peak_task_concurrency'] is None
    assert report['concurrency_error']=='wall_clock_discontinuity'
    assert report['gate_verdict']=='inconclusive'


def test_final_close_confirmation_releases_after_first_cancel_was_unknown(tmp_path, monkeypatch):
    import sys
    from test_evaluation_delivery import reference_assets
    from iatest.evaluation.stdio import StdioAgent,enroll_runner
    from iatest.evaluation.service import run_suite
    from iatest.evaluation.storage import read_json
    store,suite,_=reference_assets(tmp_path)
    script=tmp_path/'stalled.py';script.write_text('import time;time.sleep(10)', encoding="utf-8")
    enroll_runner(tmp_path,'stalled',[sys.executable,str(script)])
    target=store.get('target','answer');target.update(version='stalled',launch={'runner_ref':'stalled'});store.import_asset('target',target)
    suite.update(version='stalled');suite['trial_budget']['timeout_ms']=200;store.import_asset('suite',suite)
    monkeypatch.setattr(StdioAgent,'cancel',lambda adapter:False)
    result=run_suite(tmp_path,'demo','assets/agent/suites/answer.json')
    row=read_json(store.run_directory(result.run_id)/'report.json')['trials'][0]
    assert result.verdict=='inconclusive' and row['execution']['reason_code']=='timeout'
    assert row['resource_status']=='released' and row['metrics']['cleanup_recovered']
    assert not store.ledger.permits()


def test_unavailable_container_daemon_is_environment_failure_before_dispatch(tmp_path, monkeypatch):
    import subprocess
    from iatest.evaluation import stdio
    from iatest.evaluation.control import EvaluationError
    from iatest.execution.control import RunControl
    monkeypatch.setattr(stdio.shutil,'which',lambda name:'/trusted/docker')
    stdio.enroll_runner(tmp_path,'offline',['python'],isolation='container',image='python@sha256:'+'a'*64,docker_host='unix:///offline/docker.sock')
    monkeypatch.setattr(stdio.subprocess,'run',lambda *a,**kw:subprocess.CompletedProcess([],1,b'',b'cannot connect to daemon'))
    adapter=stdio.StdioAgent(tmp_path,'demo',{'capabilities':{},'launch':{'runner_ref':'offline'}},RunControl(timeout_seconds=5))
    try:
        with pytest.raises(EvaluationError) as error: adapter.capabilities()
        assert error.value.code=='runner_unavailable' and error.value.owner=='environment'
        assert not adapter.dispatched and adapter.process is None
    finally:adapter.close()
