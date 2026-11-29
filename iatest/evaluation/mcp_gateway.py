"""Minimal stdio MCP proxy exposing only a single trial's Gateway capabilities.

Used by external Agent bridges; it never reads a project or private oracle.
"""
from __future__ import annotations

import json
import sys
import uuid
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.error import HTTPError
from pathlib import Path


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs): return None


def main():
    raw = Path(sys.argv[1]).read_bytes()
    if len(raw) > 1048576: raise ValueError('Public tool capability file exceeds quota')
    tools = json.loads(raw)
    opener = build_opener(NoRedirect())
    def request(path='', body=None):
        req = Request(tools['gateway_url'] + path, data=json.dumps(body).encode() if body is not None else None,
                      headers={'Authorization': 'Bearer ' + tools['access_token'], 'Content-Type': 'application/json'})
        try:
            with opener.open(req, timeout=10) as response: return response.status, json.loads(response.read(1048577))
        except HTTPError as exc: return exc.code, json.loads(exc.read(1048577))
    status, catalog = request()
    if status != 200: raise ValueError('Trial tool catalog unavailable')
    mapping = {t['id'].replace('.', '_').replace('-', '_'): t for t in catalog['tools']}
    for line in sys.stdin.buffer:
        if len(line) > 1048576: break
        row = json.loads(line)
        if 'id' not in row: continue
        method, params = row.get('method'), row.get('params', {})
        result = None
        if method == 'initialize':
            requested = params.get('protocolVersion')
            version = requested if requested in {'2025-03-26', '2025-06-18', '2025-11-25'} else '2025-11-25'
            result = {'protocolVersion': version, 'capabilities': {'tools': {}}, 'serverInfo': {'name': 'iatest-trial-tools', 'version': '1'}}
        elif method == 'ping': result = {}
        elif method == 'tools/list':
            result = {'tools': [{'name': alias, 'description': 'Trial-scoped ' + tool['id'] + '. All required user approvals must precede writes; preserve the operation idempotency key.', 'inputSchema': tool['input_schema']} for alias, tool in mapping.items()]}
        elif method == 'tools/call':
            try:
                tool = mapping[params['name']]
                code, value = request('/' + tool['id'], {'call_id': 'call-' + uuid.uuid4().hex[:20], 'arguments': params.get('arguments', {})})
                result = {'content': [{'type': 'text', 'text': json.dumps(value, ensure_ascii=False)}], 'isError': code >= 400}
            except Exception as exc:
                result = {'content': [{'type': 'text', 'text': 'Tool response unavailable: ' + type(exc).__name__ + '. If a write may have committed, query by the same idempotency key; do not create a new operation.'}], 'isError': True}
        if result is None:
            reply = {'jsonrpc': '2.0', 'id': row['id'], 'error': {'code': -32601, 'message': 'Method not supported'}}
        else: reply = {'jsonrpc': '2.0', 'id': row['id'], 'result': result}
        sys.stdout.write(json.dumps(reply, ensure_ascii=False) + '\n'); sys.stdout.flush()


if __name__ == '__main__': main()
