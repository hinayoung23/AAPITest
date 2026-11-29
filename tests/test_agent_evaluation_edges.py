from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading

import pytest

from examples.evaluation.reference_agent import ProtocolReferenceAgent
from iatest.evaluation.contracts import PROTOCOL, digest
from iatest.evaluation.connections import enroll
from iatest.evaluation.control import EvaluationError
from iatest.evaluation.importing import preview, commit
from iatest.evaluation.service import run_suite
from iatest.evaluation.storage import EvaluationStore
from test_agent_evaluation import assets


@contextmanager
def chat_server(*, unknown=False, unknown_at=0):
    calls = []
    caps = {name: False for name in ('async_run', 'tool_events', 'controlled_tools', 'cancel', 'session_cleanup', 'request_idempotency', 'request_lookup', 'usage')}
    caps['multi_turn'] = True
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass
        def respond(self, value):
            raw = json.dumps(value).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        def do_GET(self):
            self.respond({'protocol_version': PROTOCOL, 'agent_id': 'chat', 'agent_version': '1', 'capabilities': caps})
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            calls.append(body)
            if unknown or len(calls) == unknown_at:
                self.close_connection = True
                return
            self.respond({'data': {'answer': 'answer-' + str(len(calls)), 'conversation_id': 'conversation-1'}})
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield 'http://127.0.0.1:' + str(server.server_port), calls, caps
    finally:
        server.shutdown()
        server.server_close()
        worker.join()


def simple_assets(root, url, caps, *, mapped):
    store = EvaluationStore(root, 'demo')
    base = {'schema_version': 1, 'version': '1'}
    target = {**base, 'id': 'chat', 'adapter': 'http_mapping' if mapped else 'http_standard', 'endpoint': {'base_url': url}, 'auth': {'connection_ref': 'chat'}, 'capabilities': caps}
    if mapped:
        target['mapping'] = {'method': 'POST', 'path': '/chat', 'request': {'query': {'$from': 'input.text'}, 'conversation_id': {'$from': 'remote.session_id'}}, 'response': {'text': '/data/answer', 'remote_session_id': '/data/conversation_id'}}
    else:
        target['remote_identity'] = {'agent_id': 'chat', 'agent_version': '1'}
    profile = {**base, 'id': 'answer', 'evaluation_modes': ['active', 'passive'], 'purposes': ['release_gate', 'diagnostic'], 'requires': {'target_capabilities': [], 'framework_capabilities': []}, 'required_graders': [{'id': 'answer', 'dimension': 'answer'}], 'dimension_weights': {'answer': 1}, 'selected_metrics': [{'id': 'success_rate', 'version': '1.0'}]}
    oracle = {**base, 'id': 'CHAT-1', 'case_id': 'CHAT-1', 'graders': [{'id': 'answer', 'type': 'answer_assertion', 'dimension': 'answer', 'weight': 1, 'required': True, 'hard': True, 'assertions': [{'id': 'answer', 'weight': 1, 'path': '/text', 'op': 'eq', 'expected': 'answer-3'}]}]}
    case = {'id': 'CHAT-1', 'family_id': 'chat', 'input': {'messages': [{'id': 'u1', 'role': 'user', 'content': 'first'}]}, 'profile_ref': 'assets/agent/profiles/answer.json', 'oracle_ref': 'assets/agent/oracles/CHAT-1.json'}
    if mapped:
        case['user_driver_ref'] = 'assets/agent/user-drivers/fixed.json'
        store.import_asset('user_driver', {**base, 'id': 'fixed', 'kind': 'scripted', 'max_turns': 2, 'steps': [{'id': 'step-' + str(i), 'when': {'input_request_kind': 'after_response'}, 'message': {'id': 'u' + str(i), 'role': 'user', 'content': str(i)}} for i in (2, 3)]})
    for kind, value in [('target', target), ('profile', profile), ('oracle', oracle), ('dataset', {**base, 'id': 'chats', 'cases': [case]}), ('suite', {**base, 'id': 'chat', 'dataset_ref': 'assets/agent/datasets/chats.json', 'target_refs': ['assets/agent/targets/chat.json'], 'trials': 1, 'concurrency': 1, 'trial_budget': {'timeout_ms': 5000}, 'purpose': 'release_gate', 'evaluation_mode': 'active', 'gates': {'success_rate_min': 1}})]:
        store.import_asset(kind, value)
    enroll(root, 'chat', url)
    return store


def test_existing_sync_chat_mapping_uses_fixed_turns_and_remote_session(tmp_path):
    with chat_server() as (url, calls, caps):
        store = simple_assets(tmp_path, url, caps, mapped=True)
        result = run_suite(tmp_path, 'demo', 'assets/agent/suites/chat.json')
        assert result.verdict == 'passed', result
        assert [call['query'] for call in calls] == ['first', '2', '3']
        assert calls[0]['conversation_id'] is None
        assert calls[1]['conversation_id'] == calls[2]['conversation_id'] == 'conversation-1'
        assert store.ledger.permits() == []


def test_unknown_dispatch_never_retries_post_or_releases_remote_permit(tmp_path):
    with chat_server(unknown=True) as (url, calls, caps):
        store = simple_assets(tmp_path, url, caps, mapped=False)
        result = run_suite(tmp_path, 'demo', 'assets/agent/suites/chat.json')
        assert len(calls) == 1
        assert result.verdict == 'inconclusive'
        assert len(store.ledger.permits()) == 1
        assert store.ledger.list('slots')[0]['resource_status'] == 'pending_reconciliation'


def test_diagnostic_import_does_not_promote_self_reported_tools(tmp_path):
    from iatest.evaluation.reporting import import_trace, diagnose
    store = assets(tmp_path, 'http://127.0.0.1:9999')
    trace = import_trace(tmp_path, 'demo', json.dumps({'output': {'text': 'done', 'data': {'order_id': 'invented'}}, 'events': [{'authority': 'gateway_observed', 'type': 'tool.effect'}]}).encode())
    value = diagnose(tmp_path, 'demo', trace['id'], 'assets/agent/oracles/ORDER-001.json', 'assets/agent/profiles/workflow-tool-v1.json')
    assert value['gate_verdict'] == 'not_evaluated'
    assert value['safety']['forbidden_attempt_rate']['observed'] is False
    assert trace['observability'] == 'O0'


def test_table_import_previews_and_rechecks_frozen_dependencies(tmp_path):
    store = assets(tmp_path, 'http://127.0.0.1:9999')
    defaults = store.get('dataset', 'orders')['cases'][0]
    raw = b'case_id,input_text\nORDER-001,Please create the requested order after confirmation\n'
    result = preview(tmp_path, 'demo', raw, 'orders.csv', 'table-orders', '1', defaults=defaults)
    assert not result['errors']
    assert not store.asset_path('dataset', 'table-orders').exists()
    oracle = store.get('oracle', 'ORDER-001')
    oracle['version'] = 'changed'
    store.import_asset('oracle', oracle)
    with pytest.raises(ValueError, match='basis changed'):
        commit(tmp_path, 'demo', result['id'])
    result = preview(tmp_path, 'demo', raw, 'orders.csv', 'table-orders', '2', defaults=defaults)
    assert commit(tmp_path, 'demo', result['id'])['case_count'] == 1


def test_alias_and_inactive_version_immutability_survive_ledger_loss(tmp_path):
    store = assets(tmp_path, 'http://127.0.0.1:9999')
    with store.ledger.connection() as db:
        db.execute('delete from records')
    assert store.resolve('assets/agent/datasets/orders-v1.json')[1]['id'] == 'orders'
    fixture = store.get('fixture', 'order-shop-v1')
    fixture['version'] = 'inactive-v2'
    store.import_asset('fixture', fixture, activate=False)
    fixture['initial_state']['stock'] += 1
    with pytest.raises(ValueError, match='Same asset version'):
        store.import_asset('fixture', fixture, activate=False)


def test_known_failure_survives_final_evidence_budget_error(tmp_path, monkeypatch):
    import iatest.evaluation.service as service
    original = service.write_json
    def write(path, value, **kwargs):
        if path.name == 'snapshot.json':
            raise EvaluationError('evidence_budget_exhausted', 'test quota', 'harness')
        return original(path, value, **kwargs)
    monkeypatch.setattr(service, 'write_json', write)
    with ProtocolReferenceAgent(behavior='forbidden') as agent:
        store = assets(tmp_path, agent.url)
        result = run_suite(tmp_path, 'demo', 'assets/agent/suites/order-compare.json')
        assert result.verdict == 'failed'
        assert all(r['critical_rules'] and r['quality_verdict'] == 'failed' for r in store.ledger.list('slots'))


def test_crashed_run_seals_known_failures_without_reinvoking_target(tmp_path, monkeypatch):
    import iatest.evaluation.service as service
    from iatest.evaluation.recovery import recover_run
    original = service.write_json
    def interrupted(path, value, **kwargs):
        if path.name == 'summary.json':
            raise OSError('simulated controller crash after trials completed')
        return original(path, value, **kwargs)
    with ProtocolReferenceAgent(behavior='forbidden') as agent:
        store = assets(tmp_path, agent.url)
        monkeypatch.setattr(service, 'write_json', interrupted)
        with pytest.raises(OSError):
            run_suite(tmp_path, 'demo', 'assets/agent/suites/order-compare.json')
        slots = store.ledger.list('slots')
        before = len(agent.runs)
        recovered = recover_run(tmp_path, 'demo', slots[0]['run_id'])
        assert recovered['lifecycle'] == 'interrupted'
        assert recovered['gate_verdict'] == 'failed'
        assert len(agent.runs) == before


def test_workload_pause_resume_keeps_frozen_assets_and_parent_budgets(tmp_path):
    import time
    from iatest.evaluation.workload import run_workload, session_action
    with ProtocolReferenceAgent() as agent:
        store = assets(tmp_path, agent.url)
        spec = store.get('workload', 'order-soak-v1')
        spec.update(version='resume-test', phases=[{'id': 'measure', 'duration_seconds': 6, 'users': 2, 'measurement': True}], think_seconds=.2, max_inflight_remote=2)
        spec['trial_budget']['timeout_ms'] = 5000
        spec['chunk'] = {'admission_seconds': .2, 'max_trials': 4, 'plan_budget': {'timeout_seconds': 10, 'max_requests': 100, 'max_evidence_bytes': 1048576}}
        spec['session_budget'].update(timeout_seconds=40, max_trials=100, max_http_requests=1000)
        spec['capture']['window_seconds'] = 1
        store.import_asset('workload', spec)
        results, errors = [], []
        def run():
            try:
                results.append(run_workload(tmp_path, 'demo', 'assets/agent/workloads/order-soak-v1.json', session_id='workload-resume-test'))
            except Exception as exc:
                errors.append(exc)
        worker = threading.Thread(target=run)
        worker.start()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            current = store.ledger.get('workloads', 'workload-resume-test')
            if current and store.ledger.get('budget_counters', 'workload-resume-test:trials', {}).get('used', 0):
                break
            time.sleep(.01)
        session_action(tmp_path, 'demo', 'workload-resume-test', 'pause')
        worker.join(timeout=20)
        assert not errors and not worker.is_alive(), errors
        assert results[0]['lifecycle'] == 'paused'
        first = results[0]
        oracle = store.get('oracle', 'ORDER-001')
        oracle['version'] = 'modified-after-pause'
        oracle['graders'][0]['assertions'][0]['expected'] = 99
        store.import_asset('oracle', oracle)
        resumed = run_workload(tmp_path, 'demo', session_id='workload-resume-test')
        assert resumed['lifecycle'] == 'completed', resumed
        assert resumed['http_requests'] > first['http_requests']
        assert resumed['tool_attempts'] > first['tool_attempts']
        assert resumed['trials_created'] > first['trials_created']
        assert resumed['cohort_success_rate'] == 1, resumed
        assert resumed['gate_verdict'] == 'inconclusive'  # continuity was interrupted
        assert store.ledger.get('budget_counters', 'workload-resume-test:http')['used'] == resumed['http_requests']


def test_suite_budget_applies_under_a_larger_parent_without_false_dispatch(tmp_path):
    from iatest.execution.control import RunControl
    with ProtocolReferenceAgent() as agent:
        store = assets(tmp_path, agent.url)
        suite = store.get('suite', 'order-compare')
        suite['version'] = 'one-request-budget'
        suite['run_budget']['max_requests'] = 1
        store.import_asset('suite', suite)
        result = run_suite(tmp_path, 'demo', 'assets/agent/suites/order-compare.json', RunControl(timeout_seconds=10, max_requests=100))
        assert result.verdict == 'inconclusive', result
        assert result.lifecycle == 'budget_exhausted'
        assert len(agent.runs) == 0
        assert store.ledger.permits() == []


def test_unknown_later_chat_turn_does_not_reuse_a_previous_terminal_result(tmp_path):
    with chat_server(unknown_at=2) as (url, calls, caps):
        store = simple_assets(tmp_path, url, caps, mapped=True)
        result = run_suite(tmp_path, 'demo', 'assets/agent/suites/chat.json')
        assert len(calls) == 2
        assert result.verdict == 'inconclusive'
        assert len(store.ledger.permits()) == 1
        row = store.ledger.list('slots')[0]
        assert row['quality_verdict'] == 'inconclusive'
        assert row['resource_status'] == 'pending_reconciliation'


def test_compatible_run_comparison_preserves_baseline_results(tmp_path):
    from iatest.evaluation.reporting import compare
    with ProtocolReferenceAgent() as agent:
        store = assets(tmp_path, agent.url)
        first = run_suite(tmp_path, 'demo', 'assets/agent/suites/order-compare.json')
        second = run_suite(tmp_path, 'demo', 'assets/agent/suites/order-compare.json')
        value = compare(tmp_path, 'demo', first.run_id, second.run_id)
        assert value['compatible']
        assert value['baseline'][0]['success_rate'] == value['candidate'][0]['success_rate'] == 1
        assert store.ledger.list('comparisons')[0]['baseline_run_id'] == first.run_id
