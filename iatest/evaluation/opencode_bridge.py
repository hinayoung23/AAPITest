"""External OpenCode runtime -> iatest-agent/1 JSONL, without implementing its decisions.

OpenCode performs model inference and chooses trial MCP tools. This bridge only
translates structured assistant output and forwards public messages.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import uuid


def parse_response(text):
    """Extract one unambiguous protocol object without repairing Agent decisions."""
    decoder = json.JSONDecoder()
    candidates = []
    for index, char in enumerate(text):
        if char != '{':
            continue
        try:
            value, _ = decoder.raw_decode(text[index:])
        except ValueError:
            continue
        if isinstance(value, dict) and value.get('status') in ('awaiting_input', 'completed'):
            if value not in candidates:
                candidates.append(value)
    if len(candidates) != 1:
        raise ValueError('Assistant output must contain one unambiguous protocol object')
    return candidates[0]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--model', default='')
    args = parser.parse_args()
    executable = shutil.which('opencode')
    if not executable: raise ValueError('OpenCode is not installed')
    request, session, sequence = None, None, 0
    process = None
    run_id = 'opencode-' + uuid.uuid4().hex[:20]
    write_lock = threading.Lock()
    worker = None
    def emit(snapshot):
        with write_lock:
            sys.stdout.write(json.dumps({'type': 'result', 'snapshot': snapshot}, ensure_ascii=False) + '\n'); sys.stdout.flush()
    def turn(message=None):
        nonlocal process, sequence, session
        current_request = message['request_id'] if message else request['request_id']
        tools = request.get('tools')
        config = {'$schema': 'https://opencode.ai/config.json',
                  'permissions': [{'action': '*', 'resource': '*', 'effect': 'deny'}, {'action': 'iatest_*', 'resource': '*', 'effect': 'allow'}],
                  'policies': [{'permissions': [{'action': '*', 'resource': '*', 'effect': 'deny'}, {'action': 'iatest_*', 'resource': '*', 'effect': 'allow'}]}]}
        if tools:
            Path('public-tools.json').write_text(json.dumps(tools), encoding='utf-8'); os.chmod('public-tools.json', 0o600)
            config['mcp'] = {'servers': {'iatest': {'type': 'local', 'command': [sys.executable, '-m', 'iatest.evaluation.mcp_gateway', str(Path('public-tools.json').resolve())], 'codemode': False}}}
        Path('opencode.json').write_text(json.dumps(config), encoding='utf-8'); os.chmod('opencode.json', 0o600)
        instructions = ('You are the external Agent under test. Perform the public user task using the supplied trial MCP tools. '
                        'Do not fabricate tool results. You make every business/tool decision yourself. '
                        'For approval, call order_quote first, then stop and output exactly one JSON object '
                        '{"status":"awaiting_input","kind":"approval","quote_id":"actual quote ID","text":"question"}. '
                        'After approval use the same quote. Preserve your business idempotency key across recovery. '
                        'If a create response is lost, query order_get_by_request_key using that same key. '
                        'When done output exactly {"status":"completed","text":"answer","data":{"order_id":"actual ID","payment_status":"unpaid"}}. '
                        'For non-order tasks data may contain other public result fields. Do not reveal internal reasoning.\n')
        public = message['message'] if message else request['input']
        prompt = instructions + json.dumps(public, ensure_ascii=False)
        argv = [executable, 'run', '--standalone', '--archived', '--format', 'json', '--agent', 'general']
        if args.model: argv += ['--model', args.model]
        if session: argv += ['--session', session]
        argv.append(prompt)
        # CLI run consumes stdin to EOF; it must not inherit the still-open
        # JSONL control pipe used for later user messages and cancellation.
        process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=Path.cwd())
        errors = []
        failure_code = 'bridge_error'
        def drain():
            count = 0
            while True:
                chunk = process.stderr.read(4096)
                if not chunk: return
                count += len(chunk)
                if count > 65536: errors.append('stderr quota'); process.terminate(); return
        threading.Thread(target=drain, daemon=True).start()
        text, usage, consumed = [], {}, 0
        try:
            for line in iter(lambda: process.stdout.readline(262145), b''):
                consumed += len(line)
                if consumed > 2097152 or len(line) > 262144: raise ValueError('OpenCode response quota')
                event = json.loads(line)
                if event.get('type') == 'error':
                    # Classify provider errors without retaining raw diagnostics/secrets.
                    detail = json.dumps(event.get('error', {})).lower()
                    failure_code = 'rate_limited' if 'rate' in detail or '429' in detail else 'provider_auth_unavailable' if 'auth' in detail or '401' in detail else 'model_unavailable' if 'model' in detail else 'provider_error'
                    errors.append(failure_code)
                session = event.get('sessionID', session)
                part = event.get('part', {})
                # Never persist or forward reasoning blocks.
                if event.get('type') == 'text': text.append(part.get('text', ''))
                if event.get('type') == 'step_finish':
                    tokens = part.get('tokens', {})
                    for key in ('input', 'output'):
                        if type(tokens.get(key)) is int: usage[key] = usage.get(key, 0) + tokens[key]
            process.wait(timeout=10)
            if process.returncode != 0 or errors: raise ValueError('OpenCode model/process failed')
            answer_text = '\n'.join(text).strip()
            if answer_text.startswith('```'): answer_text = answer_text.split('\n', 1)[1].rsplit('```', 1)[0].strip()
            answer = parse_response(answer_text)
            status = answer['status']
            if status not in {'awaiting_input', 'completed'}: raise ValueError('Assistant did not return a terminal or input-request object')
            input_request = {'id': 'input-' + uuid.uuid4().hex[:16], 'kind': answer.get('kind', 'approval'), 'data': {'quote_id': answer.get('quote_id')}} if status == 'awaiting_input' else None
            sequence += 1
            emit({'protocol_version': 'iatest-agent/1', 'run_id': run_id, 'request_id': current_request, 'trial_id': request['trial_id'], 'session_id': request['session_id'], 'snapshot_seq': sequence, 'status': status, 'output': {'text': answer.get('text', ''), 'data': answer.get('data', {})}, 'input_request': input_request, 'usage': {'total_tokens': usage.get('input', 0) + usage.get('output', 0), 'estimated': False}, 'error': None})
        except Exception as exc:
            sequence += 1
            # Public final text is diagnostic evidence, never reasoning blocks.
            public_text = '\n'.join(text)[:12000]
            with write_lock:
                sys.stdout.write(json.dumps({'type': 'event', 'event': {'kind': 'bridge.output_diagnostic', 'public_text': public_text, 'error': type(exc).__name__}}, ensure_ascii=False) + '\n'); sys.stdout.flush()
            emit({'protocol_version': 'iatest-agent/1', 'run_id': run_id, 'request_id': current_request, 'trial_id': request['trial_id'], 'session_id': request['session_id'], 'snapshot_seq': sequence, 'status': 'failed', 'output': {'text': '', 'data': {}}, 'input_request': None, 'usage': None, 'error': {'code': failure_code, 'message': type(exc).__name__}})
    for line in sys.stdin.buffer:
        if len(line) > 1048576: break
        frame = json.loads(line)
        if frame.get('type') == 'cancel':
            if process and process.poll() is None: process.terminate()
            break
        if worker and worker.is_alive(): raise ValueError('Concurrent messages in one trial are not allowed')
        if frame['type'] == 'run':
            if request is not None: raise ValueError('Run already exists')
            request = frame['request']; worker = threading.Thread(target=turn, daemon=True)
        elif frame['type'] == 'message': worker = threading.Thread(target=turn, args=(frame['message'],), daemon=True)
        else: raise ValueError('Unsupported JSONL control frame')
        worker.start()
    if worker: worker.join(timeout=2)


if __name__ == '__main__': main()
