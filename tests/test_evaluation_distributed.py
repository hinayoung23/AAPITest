import copy
import json
import threading
import time

from examples.evaluation.reference_agent import ProtocolReferenceAgent
from iatest.application.testing_service import execute_test_plan
from iatest.engines.contracts import ExecutionPlan
from iatest.evaluation.connections import enroll
from iatest.evaluation.distributed import allocate, aggregate
from iatest.evaluation.storage import EvaluationStore
from iatest.evaluation.workload import phase_arrivals
from iatest.nodes.protocol import make_controller
from iatest.nodes.store import ControllerStore
from iatest.nodes.worker import NodeWorker
from test_agent_evaluation import assets


def short_spec(store, *, scale=1):
    spec = store.get('workload', 'order-arrival-v1')
    spec.update(version='distributed', phases=[{'id': 'measurement', 'duration_seconds': 1.1*scale, 'tasks_per_second': 5/scale, 'measurement': True}], max_inflight_remote=2, distribution={'nodes': ['a', 'b']})
    spec['trial_budget']['timeout_ms'] = 5000
    spec['chunk'] = {'admission_seconds': .15, 'max_trials': 2, 'plan_budget': {'timeout_seconds': 10, 'max_requests': 100, 'max_evidence_bytes': 1048576}}
    spec['session_budget'].update(timeout_seconds=12*scale, max_trials=100, max_http_requests=2000, max_evidence_bytes=8388608)
    spec['capture']['window_seconds'] = .5
    store.import_asset('workload', spec)
    return spec


def test_striped_arrivals_and_parent_budgets_are_conserved(tmp_path):
    store = assets(tmp_path, 'http://127.0.0.1:9999'); short_spec(store)
    manifest = store.freeze('assets/agent/workloads/order-arrival-v1.json')
    plan = ExecutionPlan('distributed', 'agent', {'workload_ref': manifest['root_ref']}, budget={'timeout_seconds': 10, 'max_requests': 1000, 'max_evidence_bytes': 8388608})
    children = allocate(manifest, plan)
    assert sum(c['plan']['budget']['max_requests'] for c in children.values()) == 1000
    assert sum(c['permits'] for c in children.values()) == 2
    schedules = []
    for child in children.values():
        spec = child['bundle']['manifest']['assets'][manifest['root_ref']]['value']
        phase = spec['phases'][0]; part = spec['distribution_slice']
        schedules.append([part['node_index'] + i * part['node_count'] for i in range(phase_arrivals(spec, phase))])
    assert sorted(sum(schedules, [])) == list(range(5))
    assert len(schedules[0]) == 3 and len(schedules[1]) == 2
    unknown = aggregate(manifest, [])
    assert not unknown['coverage_complete'] and unknown['cohort_success_rate'] is None
    assert unknown['pending_remote'] is None and unknown['gate_verdict'] == 'inconclusive'


def test_two_real_nodes_run_bounded_agent_arrivals_and_merge_raw_latency(tmp_path, monkeypatch):
    with ProtocolReferenceAgent() as target:
        root = tmp_path / 'controller'; store = assets(root, target.url)
        # Exercise the same five arrivals without asserting host throughput.
        short_spec(store, scale=5)
        controller = make_controller(root, 'demo')
        threading.Thread(target=controller.serve_forever, daemon=True).start()
        nodes = ControllerStore(root, 'demo'); workers, threads = [], []
        for name in ('a', 'b'):
            token = 'DISTRIBUTED_AGENT_TEST_' + name.upper(); monkeypatch.setenv(token, 'synthetic-credential-' + name)
            nodes.enroll({'id': name, 'token_env': token, 'allowed_origins': [target.url], 'allowed_kinds': ['agent']})
            local = tmp_path / name; enroll(local, 'order-a-connection', target.url)
            worker = NodeWorker(local, 'demo', f'http://127.0.0.1:{controller.server_port}', name, token, [target.url], allowed_kinds=('agent',), lease_seconds=2)
            thread = threading.Thread(target=worker.run, daemon=True); thread.start()
            workers.append(worker); threads.append(thread)
        try:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                online = nodes.nodes()
                if len(online)==2 and all(n['online'] for n in online): break
                time.sleep(.05)
            else: raise AssertionError('Both evaluation nodes must register before dispatch')
            result = execute_test_plan(root, 'demo', {'id': 'distributed-agent', 'kind': 'agent', 'spec': {'workload_ref': 'assets/agent/workloads/order-arrival-v1.json'}, 'budget': {'timeout_seconds': 30, 'max_requests': 1000, 'max_evidence_bytes': 8388608}})
            assert result['verdict'] == 'passed', json.dumps(result, ensure_ascii=False, indent=2)
            metrics = result['metrics']
            assert metrics['N_planned'] == metrics['N_offered'] == metrics['N_created'] == metrics['cohort_samples'] == 5
            assert metrics['global_remote_permit_cap'] == 2 and metrics['pending_remote'] == 0
            assert metrics['p95_completed_ms'] is not None and metrics['completed_samples'] == 5
            assert metrics['cohort_success_rate'] == 1
            assert len(target.runs) == 5
            assert store.ledger.permits() == []
        finally:
            for worker in workers: worker.stop.set()
            for thread in threads: thread.join(timeout=5)
            for worker in workers: worker.close()
            controller.shutdown(); controller.server_close()
