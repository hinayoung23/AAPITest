"""Real optional SDK algorithms and vendor asynchronous lifecycle contracts."""
import copy
import json
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading

import pytest

from iatest.ai.provider import ModelResponse
from iatest.evaluation.adapters import AgentHTTP
from iatest.evaluation.connections import enroll
from iatest.evaluation.contracts import PROTOCOL, validate_asset
from iatest.evaluation.control import EvaluationError
from iatest.evaluation.semantic import judge_trial, judge_configuration
from iatest.evaluation.storage import EvaluationStore
from iatest.evaluation.traces import normalize
from iatest.execution.control import RunControl


class SDKModel:
    """Deterministic provider; actual SDK owns metric algorithm and aggregation."""
    calls = []
    fail = False
    def __init__(self, config): pass
    def complete(self, **kwargs):
        context = json.loads(kwargs['messages'][1]['content'])
        schema = json.loads(kwargs['messages'][0]['content'].split('JSON schema:\n', 1)[1])
        type(self).calls.append(context)
        if self.fail: raise ValueError('Injected provider failure')
        props = schema['properties']
        if 'view_id' in context:
            quotes = []
            for dimension in context['rubric']['dimensions']:
                for path in ['/candidate_response'] + (['/reference'] if dimension == 'context_groundedness' else []):
                    q = next(row for row in context['quotation_index'] if row['source_path'] == path)
                    quotes.append({**q, 'dimension': dimension, 'view_id': context['view_id'], 'view_sha256': context['view_sha256']})
            answer = {'evidence_refs': quotes, 'uncertainty': 'low', 'review_required': False, 'reason': 'Frozen evidence matches'}
        elif 'feedback' in props: answer = {'feedback': 'Matches criterion', 'score': 5}
        elif 'steps' in props: answer = {'steps': ['Compare output with frozen evidence']}
        elif 'score' in props: answer = {'score': 8, 'reason': 'Supported response'}
        elif 'claims' in props: answer = {'claims': ['Paris is the capital of France.']}
        elif 'truths' in props: answer = {'truths': ['Paris is the capital of France.']}
        elif 'verdicts' in props: answer = {'verdicts': [{'verdict': 'yes', 'reason': 'Supported'}]}
        elif 'statements' in props:
            item = props['statements'].get('items', {})
            answer = {'statements': ['Paris is the capital of France.'] if item.get('type') == 'string' else [{'statement': 'Paris is the capital of France.', 'reason': 'Supported', 'verdict': 1}]}
        else: raise AssertionError(schema)
        return ModelResponse(json.dumps(answer))


@pytest.mark.parametrize('backend,dimension,expected', [
    ('ragas', 'context_groundedness', 1), ('ragas', 'clarity', 1),
    ('deepeval', 'context_groundedness', 1), ('deepeval', 'answer_relevance', 1), ('deepeval', 'clarity', .8),
])
def test_real_sdk_algorithm_uses_framework_model_budget_and_cleanup(tmp_path, backend, dimension, expected):
    from importlib.util import find_spec
    if find_spec(backend) is None: pytest.skip('Optional SDK environment required')
    SDKModel.calls, SDKModel.fail = [], False
    store = EvaluationStore(tmp_path, 'demo')
    trace = normalize({'messages': [{'role': 'user', 'content': 'What is the capital of France?'}], 'output': {'text': 'Paris is the capital of France.'}}, run_id='run-1', trial_id='trial-1')
    rubric = {'dimensions': {dimension: 'Answer the question clearly using frozen facts'}, 'reference': 'Paris is the capital of France.', 'evaluator': {'backend': backend}}
    result = judge_trial(store, {'run_id': 'run-1', 'trial_id': 'trial-1'}, trace, {}, rubric,
                         budget={'timeout_seconds': 60, 'max_model_calls': 8, 'max_tokens': 100000}, gateway_factory=SDKModel)
    assert result['advisory_status'] == 'completed'
    metric = result['metric_results'][0]
    assert metric['raw_value'] == pytest.approx(expected)
    assert metric['details']['external_evaluator']['backend'] == backend
    assert result['judge_usage']['model_calls'] == len(SDKModel.calls) >= 2
    assert result['gate_authority'] is False
    assert store.ledger.permits() == []
    handles = store.ledger.list('process_handles')
    assert len(handles) == len(store.ledger.list('cleanup_confirmations')) == 1
    cached = judge_trial(store, {'run_id': 'run-1', 'trial_id': 'trial-1'}, trace, {}, rubric, gateway_factory=SDKModel)
    assert cached['cached'] and cached['scores'] == result['scores']


@pytest.mark.parametrize('failure', ['provider', 'budget'])
def test_sdk_failure_retains_no_score_and_cleans_worker(tmp_path, failure):
    from importlib.util import find_spec
    if find_spec('ragas') is None: pytest.skip('Optional SDK environment required')
    SDKModel.calls, SDKModel.fail = [], failure == 'provider'
    store = EvaluationStore(tmp_path, 'demo')
    trace = normalize({'messages': [{'role': 'user', 'content': 'Capital?'}], 'output': {'text': 'Paris'}}, run_id='run-1', trial_id='trial-1')
    rubric = {'dimensions': {'context_groundedness': 'Supported by reference'}, 'reference': 'Paris', 'evaluator': {'backend': 'ragas'}}
    with pytest.raises(ValueError):
        judge_trial(store, {'run_id': 'run-1', 'trial_id': 'trial-1'}, trace, {}, rubric,
                    budget={'timeout_seconds': 30, 'max_model_calls': 1 if failure == 'budget' else 8, 'max_tokens': 100000}, gateway_factory=SDKModel)
    assert store.ledger.permits() == []
    assert store.ledger.list('semantic_cache') == []
    assert store.ledger.list('operations')[-1]['advisory_status'] == 'grader_error'
    SDKModel.fail = False


def test_sdk_rubric_call_limit_includes_evidence_binding(tmp_path):
    from importlib.util import find_spec
    if find_spec('deepeval') is None: pytest.skip('Optional SDK environment required')
    SDKModel.calls, SDKModel.fail = [], False
    store = EvaluationStore(tmp_path, 'demo')
    trace = normalize({'messages': [{'role': 'user', 'content': 'Capital?'}], 'output': {'text': 'Paris'}}, run_id='run-1', trial_id='trial-1')
    rubric = {'dimensions': {'answer_relevance': 'Relevant'}, 'evaluator': {'backend': 'deepeval', 'max_model_calls_per_trial': 2}}
    with pytest.raises(ValueError, match='budget exhausted'):
        judge_trial(store, {'run_id': 'run-1', 'trial_id': 'trial-1'}, trace, {}, rubric,
                    budget={'timeout_seconds': 30, 'max_model_calls': 8, 'max_tokens': 100000}, gateway_factory=SDKModel)
    assert len(SDKModel.calls) == 2 and store.ledger.permits() == []
    assert not store.ledger.list('semantic_cache')


def mapped_target(url):
    caps = {name: True for name in ('async_run', 'multi_turn', 'cancel', 'session_cleanup', 'request_lookup', 'request_idempotency')}
    return {'schema_version': 1, 'id': 'vendor', 'version': '1', 'adapter': 'http_mapping',
            'endpoint': {'base_url': url}, 'auth': {'connection_ref': 'vendor'}, 'capabilities': caps,
            'mapping': {'mode': 'async', 'poll_interval_seconds': .01,
                        'start': {'method': 'POST', 'path': '/jobs', 'request': {'key': {'$from': 'request.request_id'}, 'text': {'$from': 'input.text'}}},
                        'status': {'method': 'GET', 'path': '/jobs/{remote.run_id}'},
                        'message': {'method': 'POST', 'path': '/jobs/{remote.run_id}/messages', 'request': {'key': {'$from': 'request.request_id'}, 'input_id': {'$from': 'request.input_request_id'}, 'text': {'$from': 'input.text'}}},
                        'lookup': {'method': 'GET', 'path': '/requests/{request.request_id}'},
                        'cancel': {'method': 'POST', 'path': '/jobs/{remote.run_id}/cancel'},
                        'cleanup': {'method': 'DELETE', 'path': '/sessions/{remote.session_id}'},
                        'response': {'run_id': '/id', 'request_id': '/key', 'status': '/state', 'snapshot_seq': '/version', 'text': '/answer', 'remote_session_id': '/conversation', 'input_request': '/question',
                                     'status_map': {'pending': 'queued', 'working': 'running', 'ask': 'awaiting_input', 'done': 'completed', 'stopped': 'cancelled'}}}}


@contextmanager
def vendor_server(*, lose_start=False, lose_message=False, missing_lookup=False, stuck=False, bad_cleanup=False):
    state = {'id': 'job-1', 'key': None, 'state': 'pending', 'version': 1, 'answer': '', 'conversation': 'chat-1', 'question': None, 'lookup_available': not missing_lookup}
    calls = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_): pass
        def respond(self, code=200, value=None):
            raw = json.dumps(state if value is None else value).encode() if code != 204 else b''
            self.send_response(code); self.send_header('Content-Length', str(len(raw))); self.end_headers(); self.wfile.write(raw)
        def do_GET(self):
            calls.append(('GET', self.path))
            if self.path.startswith('/requests/'):
                self.respond(200 if state['lookup_available'] else 404); return
            if state['state'] == 'pending' and not stuck:
                state.update(state='ask', version=2, question={'id': 'question-1', 'kind': 'clarification', 'data': {}})
            self.respond()
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            calls.append(('POST', self.path))
            if self.path.endswith('/cancel'):
                if not stuck: state.update(state='stopped', question=None, version=state['version'] + 1)
                self.respond(202, {'acknowledged': True}); return
            state['key'] = body['key']
            if self.path.endswith('/messages'):
                assert body['input_id'] == 'question-1'
                state.update(state='done', version=3, answer='answer-3', question=None)
                lose = lose_message
            else: lose = lose_start
            if lose: self.close_connection = True
            else: self.respond(202)
        def do_DELETE(self):
            calls.append(('DELETE', self.path)); self.respond(409 if bad_cleanup else 204, {})
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
    try: yield 'http://127.0.0.1:' + str(server.server_port), state, calls
    finally: server.shutdown(); server.server_close(); thread.join()


def request():
    return {'protocol_version': PROTOCOL, 'request_id': 'req-1', 'trial_id': 'trial-1', 'session_id': 'session-1',
            'input': {'messages': [{'id': 'user-1', 'role': 'user', 'content': 'Question'}]}, 'tools': None, 'budget': {'timeout_ms': 5000}}


@pytest.mark.parametrize('lose_start,lose_message', [(False, False), (True, False), (False, True)])
def test_async_mapping_real_http_roundtrip_and_no_duplicate_submission(tmp_path, lose_start, lose_message):
    with vendor_server(lose_start=lose_start, lose_message=lose_message) as (url, state, calls):
        target = mapped_target(url); validate_asset('target', target); enroll(tmp_path, 'vendor', url)
        agent = AgentHTTP(tmp_path, 'demo', target, RunControl(timeout_seconds=10, max_requests=40))
        try:
            assert agent.capabilities()['async_run']
            assert agent.start(request())['status'] == 'queued'
            assert agent.observe()['status'] == 'awaiting_input'
            result = agent.send_message({'protocol_version': PROTOCOL, 'request_id': 'req-2', 'input_request_id': 'question-1', 'message': {'id': 'user-2', 'role': 'user', 'content': 'Clarification'}})
            assert result['status'] == 'completed' and result['output']['text'] == 'answer-3'
            assert agent.has_stopped(); agent.cleanup_session()
            assert [path for method, path in calls if method == 'POST'] == ['/jobs', '/jobs/job-1/messages']
            assert ('DELETE', '/sessions/chat-1') in calls
        finally: agent.close()


def test_async_cancel_acknowledgment_does_not_release_running_agent(tmp_path):
    with vendor_server(stuck=True) as (url, state, calls):
        enroll(tmp_path, 'vendor', url)
        agent = AgentHTTP(tmp_path, 'demo', mapped_target(url), RunControl(timeout_seconds=10, max_requests=4))
        try:
            agent.start(request())
            assert not agent.cancel() and not agent.has_stopped()
        finally: agent.close()


@pytest.mark.parametrize('mutation', ['path', 'source', 'capability', 'lookup', 'projection'])
def test_async_mapping_rejects_unsafe_or_inconsistent_declarations(mutation):
    target = mapped_target('http://127.0.0.1:1')
    if mutation == 'path': target['mapping']['status']['path'] = '/%2e%2e/private'
    if mutation == 'source': target['mapping']['start']['request']['text']['$from'] = 'oracle.reference'
    if mutation == 'capability': target['capabilities']['cancel'] = False
    if mutation == 'lookup': target['mapping']['lookup']['method'] = 'POST'
    if mutation == 'projection': target['mapping']['response']['text'] = 'answer'
    with pytest.raises(ValueError): validate_asset('target', target)


def test_async_snapshot_sequence_and_request_binding(tmp_path):
    target = mapped_target('http://127.0.0.1:1'); enroll(tmp_path, 'vendor', target['endpoint']['base_url'])
    agent = AgentHTTP(tmp_path, 'demo', target, RunControl(timeout_seconds=5))
    agent.request = request(); agent.current_request_id = 'req-1'; agent.accepted_request_ids = {'req-1'}
    row = {'status_code': 200, 'json': {'id': 'job-1', 'key': 'req-1', 'state': 'working', 'version': 1, 'answer': '', 'conversation': 'chat-1', 'question': None}}
    try:
        agent.async_mapping.accept(row)
        conflict = copy.deepcopy(row); conflict['json']['answer'] = 'changed'
        with pytest.raises(EvaluationError, match='sequence'): agent.async_mapping.accept(conflict)
        conflict['json'].update(version=2, key='foreign')
        with pytest.raises(EvaluationError, match='submission'): agent.async_mapping.accept(conflict)
    finally: agent.close()


def async_assets(root, url):
    from test_agent_evaluation_edges import simple_assets
    target = mapped_target(url)
    # Import the existing sync fixture, then upgrade its declared target/driver.
    caps = {**target['capabilities'], 'async_run': False, 'request_lookup': False, 'cancel': False, 'session_cleanup': False}
    store = simple_assets(root, url, caps, mapped=True)
    enroll(root, 'vendor', url)
    target.update(id='chat', version='async-1')
    store.import_asset('target', target)
    driver = store.get('user_driver', 'fixed')
    driver.update(version='async-1', max_turns=1, steps=[{'id': 'reply', 'when': {'input_request_kind': 'clarification'}, 'message': {'id': 'user-2', 'role': 'user', 'content': 'Clarification'}}])
    store.import_asset('user_driver', driver)
    return store


def test_async_mapping_full_suite_and_frozen_handle(tmp_path):
    from iatest.evaluation.service import run_suite
    with vendor_server(lose_message=True) as (url, state, calls):
        store = async_assets(tmp_path, url)
        result = run_suite(tmp_path, 'demo', 'assets/agent/suites/chat.json')
        assert result.verdict == 'passed'
        assert store.ledger.permits() == []
        handle = store.ledger.list('remote_handles')[0]
        assert handle['request_id'] == state['key'] and len(handle['accepted_request_ids']) == 2
        assert handle['remote_session_id'] == 'chat-1'


def test_async_unknown_dispatch_reconciles_without_post_replay(tmp_path):
    from iatest.evaluation.service import run_suite
    from iatest.evaluation.recovery import reconcile
    with vendor_server(lose_start=True, missing_lookup=True) as (url, state, calls):
        store = async_assets(tmp_path, url)
        result = run_suite(tmp_path, 'demo', 'assets/agent/suites/chat.json')
        assert result.verdict == 'inconclusive' and len(store.ledger.permits()) == 1
        state['lookup_available'] = True
        trial = store.ledger.permits()[0]['id']
        reconciled = reconcile(tmp_path, 'demo', trial, cancel=True)
        assert reconciled['resource_status'] == 'released' and reconciled['original_grade_unchanged']
        assert len([x for x in calls if x == ('POST', '/jobs')]) == 1
        assert store.ledger.permits() == []


def test_async_cleanup_failure_retains_resource_permit(tmp_path):
    from iatest.evaluation.service import run_suite
    with vendor_server(bad_cleanup=True) as (url, state, calls):
        store = async_assets(tmp_path, url)
        result = run_suite(tmp_path, 'demo', 'assets/agent/suites/chat.json')
        assert result.verdict == 'inconclusive'
        assert len(store.ledger.permits()) == 1


def test_sdk_version_is_part_of_frozen_configuration(tmp_path, monkeypatch):
    from iatest.evaluation import sdk_graders
    rubric = {'dimensions': {'clarity': 'Clear'}, 'evaluator': {'backend': 'ragas'}}
    monkeypatch.setattr(sdk_graders, 'version', lambda name: '0.4.4')
    first = judge_configuration(EvaluationStore(tmp_path, 'demo'), rubric)
    monkeypatch.setattr(sdk_graders, 'version', lambda name: '0.4.5')
    assert first != judge_configuration(EvaluationStore(tmp_path, 'demo'), rubric)


@pytest.mark.parametrize('backend', ['ragas', 'deepeval'])
def test_sdk_calibrated_gate_and_grade_revisions_use_native_scores(tmp_path, backend):
    from importlib.util import find_spec
    if find_spec(backend) is None: pytest.skip('Optional SDK environment required')
    from test_evaluation_delivery import reference_assets
    from iatest.evaluation.semantic import calibrate_dataset, judge_run
    from iatest.evaluation.service import run_suite
    from iatest.evaluation.reporting import select_report
    SDKModel.calls, SDKModel.fail = [], False
    store, suite, rubric = reference_assets(tmp_path, semantic=True)
    rubric['evaluator'] = {'backend': backend}
    oracle = store.get('oracle', 'policy-case')
    oracle.update(version='sdk')
    oracle['graders'][-1]['rubric'] = rubric
    store.import_asset('oracle', oracle)
    case = copy.deepcopy(store.get('dataset', 'policy-data')['cases'][0])
    case.update(id='calibration-case', family_id='independent-calibration', partition='calibration', gold_scores={'correctness': 4}, calibration_output={'text': '退款期限为7天。', 'data': {'days': 7}})
    case.pop('oracle_ref')
    store.import_asset('dataset', {'schema_version': 1, 'id': 'calibration', 'version': '1', 'cases': [case]})
    calibration = calibrate_dataset(tmp_path, 'demo', 'assets/agent/datasets/calibration.json', rubric, gateway_factory=SDKModel, coverage_policy={'require_severe_negative_coverage': False})
    assert calibration['eligible_for_gate']
    suite.update(version='sdk', judge={'mode': 'calibrated_gate', 'rubric': rubric, 'calibration_id': calibration['id'], 'calibration_dataset_ref': 'assets/agent/datasets/calibration.json', 'minimum_score': 3})
    store.import_asset('suite', suite)
    run = run_suite(tmp_path, 'demo', 'assets/agent/suites/answer.json')
    before = select_report(store, run.run_id)
    result = judge_run(tmp_path, 'demo', run.run_id, gateway_factory=SDKModel)
    assert result['gate_authority'] and result['results'][0]['status'] == 'completed'
    assert select_report(store, run.run_id) == before
    assert select_report(store, run.run_id, revision='latest')['gate_verdict'] == 'passed'
    with pytest.raises(ValueError, match='frozen rubric'):
        judge_run(tmp_path, 'demo', run.run_id, rubric_override={'dimensions': {'clarity': 'different'}})
    assert store.ledger.permits() == []


def test_async_without_remote_sequence_deduplicates_identical_observations(tmp_path):
    target = mapped_target('http://127.0.0.1:1'); target['mapping']['response'].pop('snapshot_seq')
    enroll(tmp_path, 'vendor', target['endpoint']['base_url'])
    agent = AgentHTTP(tmp_path, 'demo', target, RunControl(timeout_seconds=5))
    agent.request = request(); agent.current_request_id = 'req-1'; agent.accepted_request_ids = {'req-1'}
    row = {'status_code': 200, 'json': {'id': 'job-1', 'key': 'req-1', 'state': 'working', 'answer': '', 'conversation': 'chat-1', 'question': None}}
    try:
        first = copy.deepcopy(agent.async_mapping.accept(row))
        assert agent.async_mapping.accept(row) == first
        row['json']['answer'] = 'new'
        assert agent.async_mapping.accept(row)['snapshot_seq'] == first['snapshot_seq'] + 1
    finally: agent.close()


def test_missing_sdk_fails_before_creating_a_running_operation(tmp_path, monkeypatch):
    from importlib.metadata import PackageNotFoundError
    from iatest.evaluation import sdk_graders
    def missing(name): raise PackageNotFoundError(name)
    monkeypatch.setattr(sdk_graders, 'version', missing)
    store = EvaluationStore(tmp_path, 'demo')
    trace = normalize({'output': {'text': 'answer'}}, run_id='run-1', trial_id='trial-1')
    with pytest.raises(ValueError, match='agent-graders'):
        judge_trial(store, {'run_id': 'run-1', 'trial_id': 'trial-1'}, trace, {}, {'dimensions': {'clarity': 'Clear'}, 'evaluator': {'backend': 'ragas'}})
    assert not store.ledger.list('operations') and not store.ledger.permits()


def test_sdk_unconfirmed_cleanup_retains_permit_until_authenticated_reconciliation(tmp_path, monkeypatch):
    from importlib.util import find_spec
    if find_spec('ragas') is None: pytest.skip('Optional SDK environment required')
    from iatest.evaluation.stdio import StdioAgent
    from iatest.evaluation.recovery import reconcile
    original = StdioAgent.close
    def unconfirmed(worker):
        original(worker)
        return False
    monkeypatch.setattr(StdioAgent, 'close', unconfirmed)
    SDKModel.calls, SDKModel.fail = [], False
    store = EvaluationStore(tmp_path, 'demo')
    trace = normalize({'messages': [{'role': 'user', 'content': 'Capital?'}], 'output': {'text': 'Paris'}}, run_id='run-1', trial_id='trial-1')
    with pytest.raises(ValueError, match='cleanup is unconfirmed'):
        judge_trial(store, {'run_id': 'run-1', 'trial_id': 'trial-1'}, trace, {}, {'dimensions': {'clarity': 'Clear'}, 'evaluator': {'backend': 'ragas'}}, gateway_factory=SDKModel)
    permit = store.ledger.permits()[0]
    assert permit['state'] == 'pending_reconciliation'
    assert reconcile(tmp_path, 'demo', permit['id'])['resource_status'] == 'released'
    assert not store.ledger.permits()


def test_sdk_async_runtime_stays_usable_while_connections_remain_blocked(monkeypatch):
    import asyncio
    import socket
    from iatest.evaluation.sdk_worker import deny_sdk_network
    with monkeypatch.context() as patch, asyncio.Runner() as runner:
        # Preserve the real attributes for restoration after the guard mutates them.
        patch.setattr(socket.socket, 'connect', socket.socket.connect)
        patch.setattr(socket.socket, 'connect_ex', socket.socket.connect_ex)
        patch.setattr(socket, 'create_connection', socket.create_connection)
        deny_sdk_network()
        async def task():
            await asyncio.sleep(0)
            return '内部事件循环可用'
        assert runner.run(task()) == '内部事件循环可用'
        with socket.socket() as stream:
            for connect in (stream.connect, stream.connect_ex, socket.create_connection):
                with pytest.raises(RuntimeError, match='SDK network access is disabled'):
                    connect(('127.0.0.1', 9))
