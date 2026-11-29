"""Declarative vendor HTTP lifecycle; no code, credentials or arbitrary origins."""
from __future__ import annotations

import copy
import re

import httpx

from iatest.evaluation.contracts import MISSING, PROTOCOL, digest, pointer
from iatest.evaluation.control import EvaluationError
from iatest.execution.control import RunControl

SOURCES = {'input.text', 'input.context', 'input.messages', 'request.request_id',
           'request.trial_id', 'request.session_id', 'request.input_request_id',
           'remote.run_id', 'remote.session_id'}
PATH_SOURCES = SOURCES - {'input.text', 'input.context', 'input.messages'}


def validate_mapping(target):
    mapping, caps = target.get('mapping', {}), target['capabilities']
    asynchronous = mapping.get('mode') == 'async'
    if bool(caps.get('async_run')) != asynchronous:
        raise ValueError('Async mapping and async_run capability must agree')
    if not asynchronous:
        return
    if caps.get('controlled_tools') or caps.get('tool_events'):
        raise ValueError('HTTP mapping does not supply authenticated tool evidence')
    for capability, endpoint in [('multi_turn', 'message'), ('cancel', 'cancel'),
                                 ('session_cleanup', 'cleanup'), ('request_lookup', 'lookup')]:
        if bool(caps.get(capability)) != (endpoint in mapping):
            raise ValueError('Mapped endpoint and capability must agree: ' + capability)
    if caps.get('request_lookup') and not caps.get('request_idempotency'):
        raise ValueError('Mapped request lookup requires idempotent request identity')
    def template(value):
        if isinstance(value, dict):
            if '$from' in value:
                if set(value) != {'$from'} or not isinstance(value['$from'], str) or value['$from'] not in SOURCES:
                    raise ValueError('Unsupported mapped request source')
            else:
                for child in value.values(): template(child)
        elif isinstance(value, list):
            for child in value: template(child)
    for name in ('start', 'status', 'message', 'cancel', 'lookup', 'cleanup'):
        if name not in mapping: continue
        spec = mapping[name]
        path = spec['path']
        if any(c in path for c in '?%#\\') or '..' in path.split('/') or '//' in path:
            raise ValueError('Mapped endpoint path must stay inside enrolled origin')
        names = re.findall(r'\{([^{}]+)\}', path)
        if set(names) - PATH_SOURCES or re.sub(r'\{[^{}]+\}', '', path).count('{') or '}' in re.sub(r'\{[^{}]+\}', '', path):
            raise ValueError('Unsupported mapped path placeholder')
        if name in {'status', 'lookup'} and (spec['method'] != 'GET' or 'request' in spec):
            raise ValueError('Mapped observation/lookup must be side effect free GET')
        if name in {'start', 'message', 'cancel'} and spec['method'] not in {'POST', 'PUT'}:
            raise ValueError('Mapped submission requires POST or PUT')
        template(spec.get('request', {}))
    for name, path in mapping['response'].items():
        if name != 'status_map': pointer({}, path)
    if 'awaiting_input' in mapping['response']['status_map'].values() and (not caps.get('multi_turn') or 'input_request' not in mapping['response']):
        raise ValueError('Mapped awaiting_input requires messages and an input_request projection')


class AsyncMapping:
    def __init__(self, adapter):
        self.agent = adapter
        self.mapping = adapter.target['mapping']
        self.run_id = None

    def context(self, message=None, input_request_id=None):
        a = self.agent
        request = a.request or {}
        messages = request.get('input', {}).get('messages', [])
        return {'input': {'text': (message or (messages[-1] if messages else {})).get('content', ''),
                          'messages': copy.deepcopy(messages), 'context': request.get('input', {}).get('context', {})},
                'request': {**request, 'request_id': a.current_request_id, 'input_request_id': input_request_id},
                'remote': {'run_id': self.run_id, 'session_id': a.remote_session}}

    def call(self, endpoint, *, message=None, input_request_id=None, control=None):
        from iatest.evaluation.adapters import path_segment
        a, spec, context = self.agent, self.mapping[endpoint], self.context(message, input_request_id)
        def source(name):
            value = pointer(context, '/' + name.replace('.', '/'))
            if value is MISSING: raise EvaluationError('protocol_error', 'Mapped source is unavailable')
            return value
        def project(value):
            if isinstance(value, dict):
                if set(value) == {'$from'}: return source(value['$from'])
                return {k: project(v) for k, v in value.items()}
            if isinstance(value, list): return [project(v) for v in value]
            return value
        path = re.sub(r'\{([^{}]+)\}', lambda m: path_segment(source(m[1])), spec['path'])
        body = project(spec.get('request', {})) if spec['method'] in {'POST', 'PUT'} or 'request' in spec else None
        return a.http(spec['method'], path, body, request_id=a.current_request_id if endpoint in {'start', 'message'} else None, control=control)

    def accept(self, row):
        from iatest.evaluation.adapters import path_segment
        if row['status_code'] not in {200, 201, 202} or not isinstance(row.get('json'), dict):
            raise EvaluationError('protocol_error', 'Mapped lifecycle response requires a snapshot')
        a, data, spec = self.agent, row['json'], self.mapping['response']
        def field(name, default=MISSING):
            value = pointer(data, spec[name], default) if name in spec else default
            if value is MISSING: raise EvaluationError('protocol_error', 'Missing mapped response field: ' + name)
            return value
        run_id, request_id = path_segment(field('run_id')), path_segment(field('request_id'))
        if request_id != a.current_request_id:
            raise EvaluationError('protocol_error', 'Mapped snapshot does not acknowledge the current submission')
        if self.run_id is not None and self.run_id != run_id:
            raise EvaluationError('protocol_error', 'Mapped run identity changed')
        raw_status = field('status')
        status = spec['status_map'].get(raw_status) if isinstance(raw_status, str) else None
        if status is None: raise EvaluationError('protocol_error', 'Unmapped remote status')
        remote_session = field('remote_session_id', None)
        if remote_session is not None:
            path_segment(remote_session)
            if a.remote_session is not None and a.remote_session != remote_session:
                raise EvaluationError('protocol_error', 'Mapped session identity changed')
        snapshot = {'protocol_version': PROTOCOL, 'run_id': run_id, 'request_id': request_id,
                    'trial_id': a.request['trial_id'], 'session_id': a.request['session_id'],
                    'snapshot_seq': field('snapshot_seq') if 'snapshot_seq' in spec else 0, 'status': status,
                    'output': {'text': field('text', ''), 'data': field('data', {})},
                    'input_request': field('input_request', None), 'usage': field('usage', None), 'error': field('error', None)}
        if 'snapshot_seq' not in spec:
            previous = copy.deepcopy(a.snapshot)
            if previous: previous['snapshot_seq'] = 0
            snapshot['snapshot_seq'] = (a.snapshot or {}).get('snapshot_seq', 0) + int(previous != snapshot)
        result = a.accept(snapshot)
        self.run_id, a.remote_session = run_id, remote_session if remote_session is not None else a.remote_session
        if callback := getattr(a, 'on_submission', None): callback()
        return result

    def submit(self, endpoint, *, message=None, input_request_id=None):
        a = self.agent
        if callback := getattr(a, 'on_submission', None): callback()
        try:
            return self.accept(self.call(endpoint, message=message, input_request_id=input_request_id))
        except (httpx.TransportError, EvaluationError) as exc:
            if isinstance(exc, EvaluationError) and exc.code not in {'target_http_error', 'rate_limited'}: raise
            if a.caps.get('request_lookup'):
                try:
                    row = self.call('lookup')
                    if row['status_code'] == 200: return self.accept(row)
                except Exception: pass
            raise EvaluationError('dispatch_unknown', 'Mapped submission may have been accepted; POST will not be replayed') from exc

    def observe(self, *, control=None):
        if control is None: self.agent.control.wait(self.mapping.get('poll_interval_seconds', .5))
        return self.accept(self.call('status', control=control))

    def cancel(self):
        a = self.agent
        if a.has_stopped(): return True
        if not a.dispatched: return True
        cleanup = RunControl(timeout_seconds=5, max_requests=20)
        try:
            if self.run_id is None and a.caps.get('request_lookup'):
                row = self.call('lookup', control=cleanup)
                if row['status_code'] == 200: self.accept(row)
            if a.has_stopped(): return True
            if not self.run_id or not a.caps.get('cancel'): return False
            row = self.call('cancel', control=cleanup)
            if row['status_code'] not in {200, 201, 202, 204}: return False
            while True:
                self.observe(control=cleanup)
                if a.has_stopped(): return True
                cleanup.wait(.2)
        except Exception:
            return False

    def cleanup(self):
        if self.agent.dispatched and self.agent.caps.get('session_cleanup'):
            row = self.call('cleanup', control=RunControl(timeout_seconds=5, max_requests=1))
            if row['status_code'] not in {200, 204}:
                raise EvaluationError('cleanup_unconfirmed', 'Mapped session cleanup was not confirmed')
