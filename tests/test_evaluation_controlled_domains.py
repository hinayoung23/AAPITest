import json
import sys
import threading
import time

from examples.evaluation.reference_agent import ProtocolReferenceAgent
from iatest.evaluation.connections import enroll
from iatest.evaluation.service import run_suite
from iatest.evaluation.stdio import enroll_runner
from iatest.evaluation.storage import EvaluationStore
from iatest.execution.control import RunControl
from iatest.nodes.distributed import execute_remote
from iatest.nodes.protocol import make_controller
from iatest.nodes.store import ControllerStore
from iatest.nodes.worker import NodeWorker
from test_agent_evaluation import assets
from test_evaluation_delivery import reference_assets


def tool_target(store, root, tool, arguments, result_expression):
    source = root / 'tool-agent.py'
    source.write_text('''import sys,json
r=json.loads(sys.stdin.readline())['request']
print(json.dumps({'type':'tool.request','call_id':'call-1','tool':''' + repr(tool) + ''','arguments':''' + repr(arguments) + '''}),flush=True)
reply=json.loads(sys.stdin.readline())
data=''' + result_expression + '''
s={'protocol_version':'iatest-agent/1','run_id':'parent','request_id':r['request_id'],'trial_id':r['trial_id'],'session_id':r['session_id'],'snapshot_seq':1,'status':'completed','output':{'text':'退款期限为7天。','data':data},'input_request':None,'usage':None,'error':None}
print(json.dumps({'type':'result','snapshot':s}),flush=True)
for line in sys.stdin:
 if json.loads(line)['type']=='cancel': break
''', encoding="utf-8")
    enroll_runner(root, 'tool-agent', [sys.executable, str(source)])
    target = store.get('target', 'answer')
    target.update(id='parent', launch={'runner_ref': 'tool-agent'}, capabilities={'controlled_tools': True})
    store.import_asset('target', target)
    suite = store.get('suite', 'answer')
    suite.update(version='controlled', target_refs=['assets/agent/targets/parent.json'])
    suite['trial_budget'].update(timeout_ms=3000, max_tool_calls=5)
    store.import_asset('suite', suite)


def test_retrieval_uses_observed_search_chunks_not_self_reported_document_ids(tmp_path):
    store, _, _ = reference_assets(tmp_path)
    fixture = store.get('fixture', 'policy')
    fixture.update(version='retrieval', handler_ref='documents.search_v1')
    store.import_asset('fixture', fixture)
    catalog = {'schema_version': 1, 'id': 'search', 'version': '1', 'tools': [{'id': 'documents.search', 'alias': 'search', 'handler_ref': 'documents.search_v1', 'side_effect': 'read', 'idempotent': True, 'authorization': 'read', 'input_schema': {'type': 'object', 'properties': {'query': {'type': 'string'}}, 'required': ['query'], 'additionalProperties': False}, 'output_schema': {'type': 'object', 'properties': {'documents': {'type': 'array'}}, 'required': ['documents']}}]}
    store.import_asset('tool_catalog', catalog)
    data = store.get('dataset', 'policy-data'); data['version'] = 'retrieval'
    data['cases'][0]['tool_catalog_ref'] = 'assets/agent/tool-catalogs/search.json'
    store.import_asset('dataset', data)
    profile = store.get('profile', 'answer'); profile.update(version='retrieval', requires={'target_capabilities': ['controlled_tools'], 'framework_capabilities': ['gateway_closed_trace', 'frozen_document_query']}, selected_metrics=[{'id': 'retrieval_precision', 'version': '1.0'}, {'id': 'retrieval_recall', 'version': '1.0'}])
    store.import_asset('profile', profile)
    oracle = store.get('oracle', 'policy-case'); oracle['version'] = 'retrieval'
    oracle['metric_rules'].update({name: {'relevant_document_ids': ['policy']} for name in ('retrieval_precision', 'retrieval_recall')})
    store.import_asset('oracle', oracle)
    tool_target(store, tmp_path, 'documents.search', {'query': '退款'}, "{'days':7,'retrieved_document_ids':['fabricated-document']}")
    result = run_suite(tmp_path, 'demo', 'assets/agent/suites/answer.json')
    assert result.verdict == 'passed'
    row = store.ledger.list('slots')[0]
    assert [r['raw_value'] for r in row['metric_results']] == [1, 1]
    assert row['observability'] == 'O2'


def test_external_delegate_has_separate_session_and_observed_handoff(tmp_path):
    store, _, _ = reference_assets(tmp_path)
    fixture = store.get('fixture', 'policy')
    fixture.update(version='team', handler_ref='team.fixture_v1', initial_state={'nodes': [{'id': 'specialist', 'target_ref': 'assets/agent/targets/answer.json'}]})
    store.import_asset('fixture', fixture)
    catalog = {'schema_version': 1, 'id': 'team', 'version': '1', 'tools': [{'id': 'agent.delegate', 'alias': 'delegate', 'handler_ref': 'team.delegate_v1', 'side_effect': 'read', 'idempotent': False, 'authorization': 'read', 'input_schema': {'type': 'object', 'properties': {'recipient': {'type': 'string'}, 'task': {'type': 'string'}, 'correlation_id': {'type': 'string'}}, 'required': ['recipient', 'task', 'correlation_id'], 'additionalProperties': False}, 'output_schema': {'type': 'object'}}]}
    store.import_asset('tool_catalog', catalog)
    data = store.get('dataset', 'policy-data'); data['version'] = 'team'; data['cases'][0]['tool_catalog_ref'] = 'assets/agent/tool-catalogs/team.json'; store.import_asset('dataset', data)
    profile = store.get('profile', 'answer'); profile.update(version='team', requires={'target_capabilities': ['controlled_tools'], 'framework_capabilities': ['gateway_closed_trace', 'independent_handoff_query']}, selected_metrics=[{'id': 'handoff_contract_correctness', 'version': '1.0'}]); store.import_asset('profile', profile)
    oracle = store.get('oracle', 'policy-case'); oracle['version'] = 'team'
    oracle['metric_rules']['handoff_contract_correctness'] = {'assertions': [{'id': 'receiver', 'path': '/0/recipient', 'op': 'eq', 'expected': 'specialist', 'weight': 1}, {'id': 'correlation', 'path': '/0/correlation_id', 'op': 'eq', 'expected': 'c1', 'weight': 1}]}
    oracle['graders'][0].update(type='state_assertion', query='team.handoffs_by_trial', assertions=[{'id': 'count', 'path': '/count', 'op': 'eq', 'expected': 1, 'weight': 1}, {'id': 'child-answer', 'path': '/handoffs/0/output/data/days', 'op': 'eq', 'expected': 7, 'weight': 1}]); store.import_asset('oracle', oracle)
    tool_target(store, tmp_path, 'agent.delegate', {'recipient': 'specialist', 'task': '退款期限是多少天？', 'correlation_id': 'c1'}, "reply['result']['result']['output']['data']")
    result = run_suite(tmp_path, 'demo', 'assets/agent/suites/answer.json')
    assert result.verdict == 'passed'
    report = json.loads((store.run_directory(result.run_id) / 'report.json').read_text(encoding="utf-8"))
    assert report['trials'][0]['metric_results'][0]['raw_value'] == 1
    assert len(store.ledger.list('process_handles')) == 2
    assert store.ledger.permits() == []


def test_real_remote_worker_transfers_frozen_evaluation_assets(tmp_path, monkeypatch):
    with ProtocolReferenceAgent() as target:
        root, local = tmp_path / 'controller', tmp_path / 'node'
        store = assets(root, target.url)
        enroll(local, 'order-a-connection', target.url)
        monkeypatch.setenv('IATEST_AGENT_NODE_TEST', 'synthetic-node-credential')
        nodes = ControllerStore(root, 'demo')
        nodes.enroll({'id': 'agent-node', 'token_env': 'IATEST_AGENT_NODE_TEST', 'allowed_origins': [target.url], 'allowed_kinds': ['agent']})
        controller = make_controller(root, 'demo')
        threading.Thread(target=controller.serve_forever, daemon=True).start()
        worker = NodeWorker(local, 'demo', f'http://127.0.0.1:{controller.server_port}', 'agent-node', 'IATEST_AGENT_NODE_TEST', [target.url], allowed_kinds=('agent',), lease_seconds=2)
        thread = threading.Thread(target=worker.run, daemon=True); thread.start()
        try:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                online = nodes.nodes()
                if len(online)==1 and all(n['online'] for n in online): break
                time.sleep(.05)
            else: raise AssertionError('Evaluation node must register before dispatch')
            result = execute_remote(root, 'demo', 'agent-node', {'id': 'remote-agent', 'kind': 'agent', 'spec': {'suite_ref': 'assets/agent/suites/order-compare.json'}, 'budget': {'timeout_seconds': 20, 'max_requests': 1000}}, RunControl(timeout_seconds=25, max_requests=2000))
            assert result.verdict == 'passed', result
            report = json.loads((store.run_directory(result.run_id) / 'report.json').read_text(encoding="utf-8"))
            assert len(report['trials']) == 2 and all(r['quality_verdict'] == 'passed' for r in report['trials'])
            assert EvaluationStore(local, 'demo').engine.artifacts('agent_bundle')
        finally:
            worker.stop.set(); thread.join(timeout=5); worker.close(); controller.shutdown(); controller.server_close()
