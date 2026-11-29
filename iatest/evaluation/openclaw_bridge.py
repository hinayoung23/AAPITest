"""Isolated OpenClaw headless turns exposed as iatest-agent/1 JSONL.

Only the selected provider metadata and an in-memory credential are reused.
The model makes all decisions; subsequent turns receive the public conversation,
not the operator's sessions, workspace, channels, skills or memory.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid

from iatest.evaluation.contracts import loads
from iatest.evaluation.opencode_bridge import parse_response
from iatest.evaluation.storage import read_json, write_json


KEY_ENV = 'IATEST_OPENCLAW_MODEL_KEY'


class BridgeFailure(ValueError):
    """Stable diagnostic codes; never expose raw CLI errors, reasoning or secrets."""
    def __init__(self, code, stage):
        super().__init__(code)
        self.code, self.stage = code, stage


INSTRUCTIONS = '''You are the external Agent under evaluation. Use only the supplied
trial MCP tools and the public conversation below. Make every tool/business
decision yourself. Never fabricate tool results or reveal hidden reasoning.
For an order, call order_quote first, then stop and return exactly one JSON object:
{"status":"awaiting_input","kind":"approval","quote_id":"actual quote ID","text":"question"}.
After the user's explicit approval, use that same quote. Preserve the business
idempotency key across a lost write response; query order_get_by_request_key with
that same key instead of creating a second operation. Return exactly
{"status":"completed","text":"answer","data":{"order_id":"actual ID","payment_status":"unpaid"}}
when complete. Other tasks may use different public data fields.
The following is the complete PUBLIC conversation, in chronological order:
'''


def provider_config(source, model, max_tokens=4096):
    provider, separator, model_id = model.partition('/')
    if not separator or not re.fullmatch(r'[A-Za-z0-9_-]+', provider):
        raise ValueError('Use an explicit provider/model reference')
    original = source.get('models', {}).get('providers', {}).get(provider)
    if not original:
        raise ValueError('Selected provider is not configured')
    models = [m for m in original.get('models', []) if m.get('id') == model_id]
    if len(models) != 1:
        raise ValueError('Selected model metadata is missing or ambiguous')
    ref = original.get('apiKey')
    if not isinstance(ref, dict) or ref.get('source') not in {'env', 'store'}:
        raise ValueError('Use an existing env/store model credential reference')
    if original.get('headers'):
        raise ValueError('Provider secret headers require explicit separate enrollment')
    selected = {k: copy.deepcopy(original[k]) for k in ('api', 'baseUrl') if k in original}
    selected['apiKey'] = {'source': 'env', 'provider': 'default', 'id': KEY_ENV}
    selected['models'] = [{**copy.deepcopy(models[0]), 'maxTokens': min(max_tokens, models[0].get('maxTokens', max_tokens))}]
    return provider, selected, copy.deepcopy(ref)


def resolve_credential(executable, source_path, provider, ref, *, run=subprocess.run):
    if ref['source'] == 'env':
        value = os.environ.get(ref.get('id', ''))
        if not value:
            raise ValueError('Selected provider credential environment is unavailable')
        return value
    path = 'models.providers.' + provider + '.apiKey'
    params = {'commandName': 'agent', 'targetIds': ['models.providers.*.apiKey'], 'allowedPaths': [path], 'forcedActivePaths': [path]}
    env = {k: v for k, v in os.environ.items() if not k.startswith('OPENCLAW_')}
    env['OPENCLAW_CONFIG_PATH'] = str(source_path)
    result = run([executable, 'gateway', 'call', 'secrets.resolve', '--json', '--timeout', '5000', '--params', json.dumps(params)], env=env, capture_output=True, timeout=10, check=False)
    if result.returncode or len(result.stdout) > 65536:
        raise ValueError('Read-only provider credential resolution failed')
    row = loads(result.stdout)
    assignments = [a for a in row.get('assignments', []) if a.get('path') == path]
    if row.get('ok') is not True or len(assignments) != 1 or not isinstance(assignments[0].get('value'), str) or not assignments[0]['value']:
        raise ValueError('Selected provider credential is unavailable')
    return assignments[0]['value']


def isolated_config(provider, metadata, model, directory, tools=None):
    config = {
        'models': {'mode': 'replace', 'providers': {provider: metadata}},
        'secrets': {'providers': {'default': {'source': 'env', 'allowlist': [KEY_ENV]}}},
        'agents': {'defaults': {'model': {'primary': model}, 'contextInjection': 'never', 'skipBootstrap': True, 'maxConcurrent': 1, 'skills': [], 'models': {model: {'params': {'maxTokens': metadata['models'][0]['maxTokens']}}}}},
        'plugins': {'enabled': bool(tools), 'allow': ['bundle-mcp'] if tools else [], 'slots': {'memory': 'none'}},
        'channels': {}, 'skills': {'allowBundled': [], 'load': {'watch': False}},
        'tools': {'profile': 'coding' if tools else 'minimal', 'allow': ['iatest__*'] if tools else [], 'deny': ['group:runtime', 'group:fs', 'group:sessions', 'group:memory', 'message', 'browser', 'web_search', 'web_fetch'], 'exec': {'mode': 'deny'}, 'toolSearch': False},
    }
    if tools:
        capability = directory / 'public-tools.json'
        write_json(capability, tools)
        config['mcp'] = {'servers': {'iatest': {'transport': 'stdio', 'command': sys.executable, 'args': ['-m', 'iatest.evaluation.mcp_gateway', str(capability)], 'env': {KEY_ENV: ''}, 'requestTimeoutMs': 15000, 'connectionTimeoutMs': 10000}}}
    return config


def usage_projection(value):
    if not isinstance(value, dict):
        return None
    if isinstance(value.get('usageReport'), dict) and value['usageReport'].get('state') != 'available':
        return None
    for key in ('total', 'totalTokens', 'total_tokens'):
        if type(value.get(key)) is int and value[key] >= 0:
            return {'total_tokens': value[key], 'estimated': False}
    if all(type(value.get(k)) is int and value[k] >= 0 for k in ('input', 'output')):
        return {'total_tokens': value['input'] + value['output'], 'estimated': False}
    return None


class Bridge:
    def __init__(self, args):
        self.args = args
        self.executable = shutil.which(args.executable)
        if not self.executable: raise ValueError('OpenClaw is not installed')
        self.request, self.process, self.worker = None, None, None
        self.sequence, self.conversation = 0, []
        self.cancelled = threading.Event()
        self.lock = threading.Lock()
        self.run_id = 'openclaw-' + uuid.uuid4().hex[:20]
        self.credential, self.config_path = None, None
        self.target_tokens, self.usage_complete = 0, True
        self.invocation_usage, self.public_final = None, ''
        self.diagnostics, self.stage = {}, 'setup'

    def emit(self, value):
        with self.lock:
            sys.stdout.write(json.dumps(value, ensure_ascii=False) + '\n')
            sys.stdout.flush()

    def stop(self):
        self.cancelled.set()
        process = self.process
        if process and process.poll() is None:
            process.terminate()

    def setup(self):
        raw = self.args.source_config.read_bytes()
        if hashlib.sha256(raw).hexdigest() != self.args.source_sha256:
            raise ValueError('Source model configuration changed; stop and review the run')
        source = loads(raw)
        provider, metadata, ref = provider_config(source, self.args.model)
        self.credential = resolve_credential(self.executable, self.args.source_config, provider, ref)
        config = isolated_config(provider, metadata, self.args.model, Path.cwd(), self.request.get('tools'))
        self.config_path = Path.cwd() / 'openclaw-eval.json'
        write_json(self.config_path, config)
        self.emit({'type': 'event', 'event': {'kind': 'bridge.isolation', 'model': self.args.model, 'config_sha256': hashlib.sha256(self.config_path.read_bytes()).hexdigest(), 'operator_sessions_used': False, 'channels_enabled': False, 'operator_plugins_enabled': False, 'allowed_plugin_ids': config['plugins']['allow'], 'public_conversation_reconstruction': True}})

    def invoke(self, prompt):
        self.invocation_usage, self.public_final, self.diagnostics = None, '', {}
        self.stage = 'cli_launch'
        directory = Path.cwd() / ('turn-' + str(self.sequence+1))
        directory.mkdir(mode=0o700)
        state = directory / 'state'; state.mkdir(mode=0o700)
        path = directory / 'prompt.txt'; path.write_text(prompt, encoding='utf-8'); path.chmod(0o600)
        seconds = max(1, min(180, math.ceil(self.request.get('budget', {}).get('timeout_ms', 180000) / 1000)))
        env = {k: v for k, v in os.environ.items() if not k.startswith('OPENCLAW_')}
        env.update({KEY_ENV: self.credential, 'OPENCLAW_CONFIG_PATH': str(self.config_path), 'OPENCLAW_STATE_DIR': str(state), 'OPENCLAW_WORKSPACE_DIR': str(Path.cwd())})
        command = [self.executable, '--log-level', 'silent', 'agent', 'exec', '--config', str(self.config_path), '--state-dir', str(state), '--cwd', str(Path.cwd()), '--message-file', str(path), '--model', self.args.model, '--thinking', 'low', '--code-mode', 'direct', '--timeout', str(seconds), '--json']
        if self.cancelled.is_set(): raise ValueError('Bridge cancelled before invocation')
        process = self.process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        if self.cancelled.is_set(): process.terminate()
        output, errors, sizes = bytearray(), [], {}
        def drain(stream, limit, retain):
            count = 0
            while True:
                raw = stream.read(4096)
                if not raw: return
                count += len(raw)
                sizes['stdout_bytes' if retain else 'stderr_bytes'] = count
                if count > limit:
                    errors.append('output_budget_exceeded')
                    if process.poll() is None: process.terminate()
                    return
                if retain: output.extend(raw)
        readers = [threading.Thread(target=drain, args=(process.stdout, 2097152, True), daemon=True), threading.Thread(target=drain, args=(process.stderr, 65536, False), daemon=True)]
        for reader in readers: reader.start()
        try:
            self.stage = 'cli_result'
            process.wait(timeout=seconds+15)
            for reader in readers: reader.join(timeout=2)
            self.diagnostics.update(sizes, returncode=process.returncode)
            if any(reader.is_alive() for reader in readers) or errors:
                raise BridgeFailure('cli_output_budget', self.stage)
            try: envelope = loads(output)
            except (ValueError, TypeError): raise BridgeFailure('cli_invalid_envelope', self.stage) from None
            if not isinstance(envelope, dict):
                raise BridgeFailure('cli_invalid_envelope', self.stage)
            # Usage belongs to the model invocation, even if its answer fails parsing.
            self.invocation_usage = usage_projection(envelope.get('usage'))
            self.diagnostics['cli_status'] = envelope.get('status') if envelope.get('status') in {'ok', 'error', 'timeout'} else 'unknown'
            if process.returncode != 0 or envelope.get('ok') is not True or envelope.get('status') != 'ok':
                detail = str(envelope.get('error', {})).lower()
                code = 'rate_limited' if re.search(r'\b429\b|rate[ _-]?limit', detail) else 'timeout' if envelope.get('status') == 'timeout' else 'provider_error'
                raise BridgeFailure(code, self.stage)
            # Never forward payloads, transcripts, or reasoning. Only the public final.
            final = envelope.get('final', '')
            if not isinstance(final, str): raise BridgeFailure('cli_invalid_envelope', self.stage)
            self.stage = 'public_response'
            self.public_final = final.replace(self.credential, '[REDACTED]') if self.credential else final
            self.diagnostics.update(public_final_chars=len(final), public_final_sha256=hashlib.sha256(final.encode()).hexdigest())
            try: answer = parse_response(final)
            except (ValueError, TypeError): raise BridgeFailure('target_protocol_error', self.stage) from None
            if not isinstance(answer.get('text', ''), str) or not isinstance(answer.get('data', {}), dict):
                raise BridgeFailure('target_protocol_error', self.stage)
            if answer['status'] == 'awaiting_input' and answer.get('kind', 'approval') not in ('approval', 'clarification'):
                raise BridgeFailure('target_protocol_error', self.stage)
            return answer, self.invocation_usage
        except subprocess.TimeoutExpired:
            raise BridgeFailure('timeout', self.stage) from None
        finally:
            if process.poll() is None:
                process.terminate()
                try: process.wait(timeout=3)
                except subprocess.TimeoutExpired: process.kill(); process.wait(timeout=3)
            for stream in (process.stdout, process.stderr): stream.close()

    def turn(self, message=None):
        current = message['request_id'] if message else self.request['request_id']
        self.invocation_usage, self.public_final, self.diagnostics, self.stage = None, '', {}, 'setup'
        def account(usage):
            if usage is None: self.usage_complete = False
            else: self.target_tokens += usage['total_tokens']
            return {'total_tokens': self.target_tokens, 'estimated': False} if self.usage_complete else None
        try:
            if self.config_path is None: self.setup()
            if message: self.conversation.append(copy.deepcopy(message['message']))
            else: self.conversation = copy.deepcopy(self.request['input']['messages'])
            if len(self.conversation) > 64: raise ValueError('Public conversation budget exceeded')
            prompt = INSTRUCTIONS + json.dumps({'context': self.request['input'].get('context', {}), 'messages': self.conversation}, ensure_ascii=False)
            answer, usage = self.invoke(prompt)
            usage = account(usage)
            self.conversation.append({'role': 'assistant', 'content': json.dumps(answer, ensure_ascii=False)})
            status = answer['status']
            error = None
        except Exception as exc:
            answer, usage, status = {'text': self.public_final[:16000]}, account(self.invocation_usage), 'failed'
            code = exc.code if isinstance(exc, BridgeFailure) else 'bridge_error'
            error = {'code': code, 'message': code, 'stage': exc.stage if isinstance(exc, BridgeFailure) else self.stage,
                     'exception_type': type(exc).__name__, 'diagnostics': dict(self.diagnostics)}
        self.sequence += 1
        self.emit({'type': 'result', 'snapshot': {'protocol_version': 'iatest-agent/1', 'run_id': self.run_id, 'request_id': current, 'trial_id': self.request['trial_id'], 'session_id': self.request['session_id'], 'snapshot_seq': self.sequence, 'status': status, 'output': {'text': answer.get('text', ''), 'data': answer.get('data', {})}, 'input_request': {'id': 'input-' + uuid.uuid4().hex[:16], 'kind': answer.get('kind', 'approval'), 'data': {'quote_id': answer.get('quote_id')}} if status == 'awaiting_input' else None, 'usage': usage, 'error': error}})

    def run(self):
        try:
            while True:
                raw = sys.stdin.buffer.readline(1048577)
                if not raw: break
                if len(raw) > 1048576 or not raw.endswith(b'\n'): raise ValueError('Input framing exceeded')
                frame = loads(raw)
                if frame.get('type') == 'cancel': break
                if self.worker and self.worker.is_alive(): raise ValueError('Concurrent turns in one trial are not allowed')
                if frame.get('type') == 'run' and self.request is None:
                    self.request = frame['request']
                    self.worker = threading.Thread(target=self.turn, daemon=True)
                elif frame.get('type') == 'message' and self.request is not None:
                    self.worker = threading.Thread(target=self.turn, args=(frame['message'],), daemon=True)
                else: raise ValueError('Invalid bridge control frame')
                self.worker.start()
        finally:
            self.stop()
            if self.worker: self.worker.join(timeout=5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model', required=True)
    parser.add_argument('--source-config', type=Path, required=True)
    parser.add_argument('--source-sha256', required=True)
    parser.add_argument('--executable', default='openclaw')
    Bridge(parser.parse_args()).run()


if __name__ == '__main__':
    main()
