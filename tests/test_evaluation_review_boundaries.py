"""Counterexamples found after the real 24-hour acceptance; no model calls."""
import copy
from datetime import UTC, datetime, timedelta
import json
from types import SimpleNamespace

import pytest

from iatest.evaluation.cli import initialize
from iatest.evaluation.storage import EvaluationStore


@pytest.mark.parametrize(('duration','rate','expected'),[(.35,1,0),(2.2,1,2)])
def test_idle_open_loop_does_not_create_or_charge_empty_chunks(tmp_path,duration,rate,expected):
    from examples.evaluation.reference_agent import ProtocolReferenceAgent
    from test_agent_evaluation import assets
    from iatest.evaluation.workload import run_workload
    from iatest.evaluation.storage import read_json
    with ProtocolReferenceAgent() as agent:
        store = assets(tmp_path,agent.url)
        spec = store.get('workload','order-arrival-v1')
        spec.update(version='idle-chunks',phases=[{'id':'measurement','duration_seconds':duration,'tasks_per_second':rate,'measurement':True}])
        spec['chunk']['admission_seconds']=.01
        spec['session_budget']['timeout_seconds']=20
        store.import_asset('workload',spec)
        report = run_workload(tmp_path,'demo','assets/agent/workloads/order-arrival-v1.json')
        assert report['N_planned']==report['N_offered']==report['trials_created']==expected
        assert len(report['chunks'])==expected
        assert all(read_json(store.run_directory(name)/'summary.json')['trials']>0 for name in report['chunks'])
        assert report['pending_remote']==0 and len(agent.runs)==expected
        assert not store.ledger.permits()


@pytest.mark.parametrize('name',['files.py','windows_permissions.py'])
def test_runtime_identity_includes_private_evidence_writer(name,monkeypatch):
    from importlib import resources
    from iatest.evaluation.service import runtime_metadata
    before = runtime_metadata()
    original = resources.files
    class Modified:
        def read_bytes(self): return original('iatest.core').joinpath(name).read_bytes()+b'\n# changed writer\n'
    class Core:
        def joinpath(self,child):
            return Modified() if child==name else original('iatest.core').joinpath(child)
    monkeypatch.setattr(resources,'files',lambda package:Core() if package=='iatest.core' else original(package))
    assert runtime_metadata()['implementation_sha256'] != before['implementation_sha256']


def distributed_job(tmp_path, *, state='pending', start=None, result=None):
    from iatest.nodes.store import ControllerStore
    store = EvaluationStore(tmp_path, 'demo')
    controller = ControllerStore(tmp_path, 'demo')
    plan = {'id': 'child', 'kind': 'agent', 'spec': {'bundle_id': 'bundle-a'}}
    with controller.connection() as db:
        db.execute('insert into jobs(id,run_id,node_id,plan,state,instance,created,updated,start,result,proof) values(?,?,?,?,?,?,?,?,?,?,?)',
                   ('job-a', 'distributed-test', 'a', json.dumps(plan), state, 'instance-a', 1, 1, start,
                    json.dumps(result) if result is not None else None, 'test-proof'))
    store.ledger.put('distributed_workloads', 'distributed-test', {'id': 'distributed-test', 'bundle_ids': {'a': 'bundle-a'}})
    assert store.ledger.reserve_permit('permit-a', 'distributed-test', {'node_id': 'a'})
    return store, controller


@pytest.mark.parametrize('state', ['pending', 'preparing', 'ready'])
def test_queued_remote_job_does_not_release_capacity_during_readonly_reconciliation(tmp_path, state):
    from iatest.evaluation.distributed import reconcile
    store, controller = distributed_job(tmp_path, state=state)
    result = reconcile(tmp_path, 'demo', 'distributed-test')
    assert result['pending_capacity'] == 1 and result['released_capacity'] == 0
    assert len(store.ledger.permits()) == 1 and controller.job('job-a')['state'] == state


def test_running_remote_job_cannot_use_an_old_result_to_release_capacity(tmp_path):
    from iatest.evaluation.distributed import reconcile
    store, _ = distributed_job(tmp_path, state='running', start=1, result={'metrics': {'workload': {'pending_remote': 0}}})
    assert reconcile(tmp_path, 'demo', 'distributed-test')['pending_capacity'] == 1
    assert store.ledger.permits()


@pytest.mark.parametrize('reported',[None,1,False])
def test_remote_cleanup_requires_matching_canonical_and_transferred_resource_counts(tmp_path,reported):
    from iatest.evaluation.distributed import reconcile
    result = {'metrics':{'workload':{'pending_remote':0}},'outputs':{'workload_report':{'report':{'pending_remote':reported}}}}
    store,_ = distributed_job(tmp_path,state='completed',start=1,result=result)
    assert reconcile(tmp_path,'demo','distributed-test')['pending_capacity'] == 1
    assert store.ledger.permits()


@pytest.mark.parametrize('cancel', [False, True])
def test_remote_capacity_can_be_released_after_confirmed_prestart_stop(tmp_path, cancel):
    from iatest.evaluation.distributed import reconcile
    store, controller = distributed_job(tmp_path, state='pending' if cancel else 'cancelled')
    result = reconcile(tmp_path, 'demo', 'distributed-test', cancel=cancel)
    assert result['released_capacity'] == 1 and result['pending_capacity'] == 0
    assert not store.ledger.permits() and controller.job('job-a')['state'] == 'cancelled'


def refresh_store(tmp_path):
    store = EvaluationStore(tmp_path, 'demo'); initialize(store)
    policy = store.get('refresh_policy', 'agent-refresh-v1')
    policy.update(version='review-boundaries', jobs=[policy['jobs'][0]])
    policy['execution']['backoff_seconds'] = [1, 1]
    store.import_asset('refresh_policy', policy)
    return store, 'assets/agent/refresh-policies/agent-refresh-v1.json'


def test_failed_source_watch_retries_a_new_capture_instead_of_conflicting_with_sealed_manifest(tmp_path):
    from iatest.evaluation.refresh import tick
    from iatest.evaluation.sources import watch_sources
    from test_agent_evaluation_operations import Sources
    store, reference = refresh_store(tmp_path)
    class Recovering(Sources):
        calls = 0
        status = 503
    ids = []
    def execute(root, project, job, operation_id):
        ids.append(operation_id)
        return watch_sources(root, project, job['resource_ref'], client_factory=Recovering, operation_id=operation_id)
    stamp = datetime.now(UTC)
    first = tick(tmp_path, 'demo', reference, stamp=stamp, executor=execute)[0]
    assert first['monitoring_gap'] and first['retry_at']
    calls = Recovering.calls
    Recovering.status = 200
    second = tick(tmp_path, 'demo', reference, stamp=stamp+timedelta(seconds=2), executor=execute)[0]
    assert not second['monitoring_gap'] and second['last_success_at']
    assert Recovering.calls > calls and ids[0] != ids[1]
    assert store.ledger.get('operations', ids[0])['lifecycle'] == 'error'
    assert store.ledger.get('operations', ids[1])['lifecycle'] == 'completed'


def test_retry_acknowledges_only_the_frozen_event_batch(tmp_path):
    from iatest.evaluation.refresh import tick
    store, reference = refresh_store(tmp_path)
    old = store.ledger.emit('source_hint', {'family_id': 'tau2'}, 'old-hint')
    calls = []
    def execute(root, project, job, operation_id):
        calls.append(operation_id)
        if len(calls) == 1: raise ValueError('temporary failure')
        return {'id': operation_id, 'lifecycle': 'completed'}
    stamp = datetime.now(UTC)
    tick(tmp_path, 'demo', reference, stamp=stamp, executor=execute)
    new = store.ledger.emit('source_hint', {'family_id': 'tau2'}, 'new-hint')
    tick(tmp_path, 'demo', reference, stamp=stamp+timedelta(seconds=2), executor=execute)
    key = 'agent-refresh-v1:source-watch-hourly:'
    assert store.ledger.get('event_deliveries', key+old)
    assert not store.ledger.get('event_deliveries', key+new)
    tick(tmp_path, 'demo', reference, stamp=stamp+timedelta(seconds=3), executor=execute)
    assert store.ledger.get('event_deliveries', key+new) and len(set(calls)) == 3


def test_required_action_recall_uses_committed_effect_when_response_was_lost():
    from iatest.evaluation.metrics import evaluate_metrics
    profile = {'selected_metrics': [{'id': 'required_action_recall', 'version': '1.0'}]}
    oracle = {'metric_rules': {'required_action_recall': {'tools': ['order.create']}}}
    trace = {'provenance': {'tools': {'authority': 'gateway_observed', 'collector': 'test', 'observed_at': None, 'mapping_version': '1'}}, 'completeness': {'tools': 'complete'},
             'tool_events': [
                 {'type': 'tool.start', 'authority': 'gateway_observed', 'payload': {'tool': 'order.create', 'call_id': 'c1', 'initiator': 'agent'}},
                 {'type': 'tool.effect', 'authority': 'gateway_observed', 'payload': {'tool': 'order.create', 'call_id': 'c1', 'initiator': 'agent', 'effect_id': 'e1'}},
                 {'type': 'tool.result', 'authority': 'gateway_observed', 'payload': {'tool': 'order.create', 'call_id': 'c1', 'initiator': 'agent', 'status': 'failed', 'fault_id': 'lost-response'}}]}
    result = evaluate_metrics(profile, oracle, trace, {}, {})[0]
    assert result['status'] == 'graded' and result['raw_value'] == 1
    for authority, initiator in [('target_reported','agent'), ('gateway_observed','framework')]:
        altered = copy.deepcopy(trace)
        altered['tool_events'][1].update(authority=authority)
        altered['tool_events'][1]['payload']['initiator'] = initiator
        assert evaluate_metrics(profile, oracle, altered, {}, {})[0]['raw_value'] == 0


def test_target_driver_error_is_counted_by_error_owner():
    from iatest.evaluation.metrics import aggregate_metrics
    profile = {'selected_metrics': [{'id': 'target_error_rate', 'version': '1.0'}]}
    row = {'case_id': 'c', 'repeat_index': 1, 'quality_verdict': 'failed',
           'execution': {'status': 'error', 'remote_status': 'awaiting_input', 'reason_code': 'driver_error', 'error': {'owner': 'target', 'code': 'driver_error'}}}
    result = aggregate_metrics([row], [{'id': 'c'}], 1, profile, {})[0]
    assert result['raw_value'] == 1
    row['execution']['error']['owner'] = 'harness'
    assert aggregate_metrics([row], [{'id': 'c'}], 1, profile, {})[0]['raw_value'] == 0


@pytest.mark.parametrize('header', ['nan', 'inf', '-inf', '1e1000', 'not-a-date'])
def test_invalid_retry_after_never_crashes_or_schedules_nonfinite_time(header):
    from iatest.evaluation.monitoring import retry_after
    assert retry_after({'Retry-After': header}, stamp=datetime(2026,1,1,tzinfo=UTC)) is None


@pytest.mark.parametrize('payload', [b'[]', b'null', b'{"ok":true,"channels":[]}', b'{"ok":true,"channels":{"qqbot":null}}'])
def test_invalid_health_payload_is_a_classified_probe_failure(tmp_path, monkeypatch, payload):
    from iatest.evaluation import soak_guard
    monkeypatch.setattr(soak_guard.subprocess, 'run', lambda *a, **k:SimpleNamespace(returncode=0, stdout=payload))
    result = soak_guard.main_health('test-openclaw', tmp_path/'config.json')
    assert not result['ok'] and result['reason_code'] == 'invalid_health_response'


def test_retry_does_not_reset_the_refresh_cycle_model_budget(tmp_path):
    from iatest.ai.provider import ModelResponse, TokenUsage
    from iatest.evaluation.ai import AIRoles
    from iatest.evaluation.refresh import tick
    store = EvaluationStore(tmp_path,'demo'); initialize(store)
    policy = store.get('refresh_policy','agent-refresh-v1')
    policy.update(version='retry-model-budget',jobs=[policy['jobs'][1]])
    policy['jobs'][0]['budget'].update(max_model_calls=1,max_tokens=40000)
    policy['execution']['backoff_seconds'] = [1,1]
    store.import_asset('refresh_policy',policy)
    class Model:
        calls = 0
        def __init__(self,*_): pass
        def complete(self,**_):
            type(self).calls += 1
            return ModelResponse('{}',usage=TokenUsage(total_tokens=10))
    scopes = []
    def execute(root,project,job,operation_id):
        scopes.append(job['budget']['_parent_budget']['scope'])
        AIRoles(store,operation_id,job['budget'],gateway_factory=Model).ask('standards_researcher','test',{}, {'type':'object'})
        raise ValueError('Failure after a billable model response')
    stamp = datetime.now(UTC); reference = 'assets/agent/refresh-policies/agent-refresh-v1.json'
    tick(tmp_path,'demo',reference,stamp=stamp,executor=execute)
    tick(tmp_path,'demo',reference,stamp=stamp+timedelta(seconds=2),executor=execute)
    assert Model.calls == 1 and len(scopes) == 2 and scopes[0] == scopes[1]
    assert store.ledger.get('ai_parent_budgets',scopes[0])['calls'] == 1


def test_crash_after_refresh_result_reuses_identity_without_consuming_a_new_hint(tmp_path):
    from iatest.evaluation.refresh import tick
    store,reference = refresh_store(tmp_path)
    old = store.ledger.emit('source_hint',{'family_id':'tau2'},'crash-old')
    paid_calls, operations = [], []
    def execute(root,project,job,operation_id):
        operations.append(operation_id)
        saved = store.ledger.get('crash_test_results',operation_id)
        if saved: return saved
        paid_calls.append(operation_id)
        result = {'id':operation_id,'lifecycle':'completed'}
        store.ledger.put('crash_test_results',operation_id,result)
        if len(paid_calls) == 1: raise SystemExit('Injected worker crash before acknowledgment')
        return result
    stamp = datetime.now(UTC)
    with pytest.raises(SystemExit): tick(tmp_path,'demo',reference,stamp=stamp,executor=execute)
    new = store.ledger.emit('source_hint',{'family_id':'tau2'},'crash-new')
    tick(tmp_path,'demo',reference,stamp=stamp+timedelta(seconds=1),executor=execute)
    key = 'agent-refresh-v1:source-watch-hourly:'
    assert operations[0] == operations[1] and len(paid_calls) == 1
    assert store.ledger.get('event_deliveries',key+old) and not store.ledger.get('event_deliveries',key+new)
    tick(tmp_path,'demo',reference,stamp=stamp+timedelta(seconds=2),executor=execute)
    assert len(paid_calls) == 2 and store.ledger.get('event_deliveries',key+new)


@pytest.mark.parametrize('failure,reason', [('timeout','health_probe_timeout'),('launch','health_cli_launch_error'),
                                         ('exit','health_cli_exit'),('budget','health_output_budget')])
def test_health_probe_failures_keep_safe_diagnostics(tmp_path,monkeypatch,failure,reason):
    from iatest.evaluation import soak_guard
    def run(*args,**kwargs):
        if failure == 'timeout': raise soak_guard.subprocess.TimeoutExpired(args[0],10,output=b'private-payload',stderr=b'private-secret')
        if failure == 'launch': raise OSError('private-secret path')
        return SimpleNamespace(returncode=1 if failure=='exit' else 0,
                               stdout=b'private-secret' if failure=='exit' else b'x'*1048577)
    monkeypatch.setattr(soak_guard.subprocess,'run',run)
    result = soak_guard.main_health('test-openclaw',tmp_path/'config.json')
    assert not result['ok'] and result['reason_code'] == reason
    assert 'private-' not in json.dumps(result)
