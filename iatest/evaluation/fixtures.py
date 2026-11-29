"""Registered retrieval and external Agent delegation fixtures."""
from __future__ import annotations

import copy
import re
import time
import uuid

from iatest.evaluation.adapters import AgentHTTP, TERMINAL
from iatest.evaluation.contracts import PROTOCOL
from iatest.evaluation.control import EvaluationError
from iatest.evaluation.service import frozen_value
from iatest.evaluation.stdio import StdioAgent
from iatest.execution.control import RunControl

CONTROLLED = {'documents.search_v1', 'team.fixture_v1'}


class DocumentFixture:
    def __init__(self, fixture):
        self.initial = copy.deepcopy(fixture['initial_state'])
        self.documents = copy.deepcopy(fixture['initial_state']['documents'])
        self.searches = []

    def invoke(self, name, arguments):
        if name != 'documents.search': raise ValueError('Document tool is not registered')
        query, limit = arguments['query'], arguments.get('limit', 3)
        if type(limit) is not int or not 1 <= limit <= 10 or not isinstance(query, str) or not query.strip():
            raise ValueError('Search query/limit is invalid')
        terms = re.findall(r'[\w]+', query.casefold())
        scored = []
        for index, document in enumerate(self.documents):
            text = document['text'].casefold()
            score = sum(text.count(term) for term in terms)
            if score: scored.append((-score, index, document))
        result = [copy.deepcopy(d) for _, _, d in sorted(scored)[:limit]]
        self.searches.append({'query': query, 'document_ids': [d['id'] for d in result]})
        return {'documents': result}, None

    def snapshot(self):
        return {**copy.deepcopy(self.initial), 'documents': copy.deepcopy(self.documents), 'searches': copy.deepcopy(self.searches)}


class TeamFixture:
    def __init__(self, root, project, store, manifest, fixture, recorder, control, slot, scope_limit=32):
        self.root, self.project, self.store, self.manifest = root, project, store, manifest
        self.nodes = fixture['initial_state']['nodes']
        self.recorder, self.control, self.slot = recorder, control, slot
        self.handoffs = []
        self.scope_limit = scope_limit

    def invoke(self, name, arguments):
        if name != 'agent.delegate': raise ValueError('Delegation tool is not registered')
        receiver = next((n for n in self.nodes if n['id'] == arguments['recipient']), None)
        if receiver is None: raise ValueError('Delegation recipient is not registered')
        target = frozen_value(self.manifest, receiver['target_ref'])
        key = 'handoff-' + uuid.uuid4().hex[:24]
        request = {'protocol_version': PROTOCOL, 'trial_id': key, 'request_id': 'req-' + uuid.uuid4().hex[:24], 'session_id': 'session-' + uuid.uuid4().hex[:24], 'input': {'messages': [{'id': 'u1', 'role': 'user', 'content': arguments['task']}], 'context': copy.deepcopy(arguments.get('context', {}))}, 'tools': None, 'budget': {'timeout_ms': min(60000, max(1, (self.control.remaining() or 60) * 1000))}}
        if not self.store.ledger.reserve_permit(key, self.slot.get('workload_id', self.slot['run_id']), {'parent_trial_id': self.slot['trial_id'], 'target_id': target['id'], 'run_id': self.slot['run_id'], 'request_id': request['request_id'], 'session_id': request['session_id']}, scope_limit=self.scope_limit):
            raise EvaluationError('delegation_capacity_exhausted', 'No global remote permit for child Agent')
        row = {'handoff_id': key, 'correlation_id': arguments['correlation_id'], 'sender': self.slot['target_id'], 'recipient': receiver['id'], 'context': copy.deepcopy(arguments.get('context', {})), 'target_ref': receiver['target_ref']}
        self.recorder.emit('handoff.start', 'framework_observed', row)
        adapter = None
        self.store.ledger.put('slots', key, {'run_id': self.slot['run_id'], 'trial_id': key, 'case_id': self.slot['case_id'], 'target_id': target['id'], 'target_ref': receiver['target_ref'], 'parent_trial_id': self.slot['trial_id'], 'execution': {'status': 'invoking'}})
        self.store.ledger.put('remote_handles', key, {'request_id': request['request_id'], 'session_id': request['session_id']})
        started = time.monotonic()
        stopped = False
        try:
            control = RunControl(timeout_seconds=request['budget']['timeout_ms'] / 1000, request_parent=self.control, cancellation_check=lambda: bool(self.control.reason()))
            adapter = (StdioAgent if target['adapter'] == 'stdio' else AgentHTTP)(self.root, self.project, target, control)
            adapter.capabilities()
            snapshot = adapter.start(request)
            while snapshot['status'] not in TERMINAL:
                if snapshot['status'] == 'awaiting_input': raise ValueError('Delegate requires an undeclared user interaction')
                snapshot = adapter.observe()
            row.update(status=snapshot['status'], output=snapshot['output'], duration_ms=(time.monotonic() - started) * 1000)
            if snapshot['status'] != 'completed': raise EvaluationError('delegate_failed', 'External delegate failed')
            return {'handoff_id': key, 'correlation_id': arguments['correlation_id'], 'recipient': receiver['id'], 'output': copy.deepcopy(snapshot['output'])}, None
        except Exception as exc:
            row.update(status='error', error=type(exc).__name__, duration_ms=(time.monotonic() - started) * 1000)
            raise
        finally:
            if adapter:
                self.store.ledger.put('remote_handles', key, {'request_id': request['request_id'], 'session_id': request['session_id'], 'remote_run_id': (adapter.snapshot or {}).get('run_id'), 'accepted_request_ids': sorted(adapter.accepted_request_ids)})
                try:
                    stopped = adapter.has_stopped() or adapter.cancel()
                    if stopped: adapter.cleanup_session()
                except Exception: stopped = False
                finally:
                    closed = adapter.close()
                    if target['adapter'] == 'stdio' and type(closed) is bool: stopped = closed
            else: stopped = True
            if stopped: self.store.ledger.release_permit(key, confirmed=True)
            else: self.store.ledger.release_permit(key, confirmed=False)
            row['resource_status'] = 'released' if stopped else 'pending_reconciliation'
            self.handoffs.append(row)
            self.recorder.emit('handoff.result', 'framework_observed', row)

    def snapshot(self):
        return {'handoffs': copy.deepcopy(self.handoffs), 'count': len(self.handoffs)}


def validate_fixture(fixture, catalog, manifest):
    handler = fixture['handler_ref']
    if handler == 'documents.search_v1':
        from iatest.evaluation.reference import validate_reference
        validate_reference({**fixture, 'handler_ref': 'documents.reference_v1'})
        allowed = {'documents.search': 'documents.search_v1'}
    elif handler == 'team.fixture_v1':
        nodes = fixture['initial_state'].get('nodes', [])
        if not nodes or len(nodes) > 20 or len({n['id'] for n in nodes}) != len(nodes): raise ValueError('Delegation nodes must be nonempty and unique')
        for node in nodes:
            target = frozen_value(manifest, node['target_ref'])
            if target['adapter'] not in {'http_standard', 'http_mapping', 'stdio'}: raise ValueError('Delegate adapter is unavailable')
        allowed = {'agent.delegate': 'team.delegate_v1'}
    else: raise ValueError('Controlled fixture is not registered')
    if any(t['id'] not in allowed or t['handler_ref'] != allowed[t['id']] or t['authorization'] != 'read' or t['side_effect'] != 'read' for t in catalog['tools']):
        raise ValueError('Controlled fixture tool contract differs from registered handlers')
    return True
