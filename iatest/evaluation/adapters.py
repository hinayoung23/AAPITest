"""Bounded external HTTP invocation; provider runtimes stay outside IATest."""
from __future__ import annotations

import copy
import time
import re
import uuid
from urllib.parse import urlsplit

import httpx

from iatest.ai.connections import endpoint_origin
from iatest.engines.http import HTTPExecutor, NetworkScope
from iatest.evaluation.connections import resolve
from iatest.evaluation.contracts import MISSING, PROTOCOL, canonical, digest, loads, pointer
from iatest.evaluation.control import EvaluationError
from iatest.execution.control import RunControl

TERMINAL = {"completed", "failed", "cancelled"}
TRANSITIONS = {
    "queued": {"queued", "running", "awaiting_input", "completed", "failed", "cancelling", "cancelled"},
    "running": {"running", "awaiting_input", "completed", "failed", "cancelling", "cancelled"},
    "awaiting_input": {"awaiting_input", "running", "completed", "failed", "cancelling", "cancelled"},
    "cancelling": {"cancelling", "completed", "failed", "cancelled"},
    **{status: {status} for status in TERMINAL},
}


def charge_cleanup(control):
    """Cleanup ignores cancellation but remains inside all HTTP count budgets."""
    from contextlib import ExitStack
    chain, seen, current = [], set(), control
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if not current.request_parent or getattr(current, "accounts_requests_locally", False):
            chain.append(current)
        current = getattr(current, "parent", None) or current.request_parent
    with ExitStack() as stack:
        for item in chain:
            stack.enter_context(item.request_lock)
        if any(c.max_requests is not None and c.requests_started >= c.max_requests for c in chain):
            raise EvaluationError("cleanup_budget_exhausted", "No HTTP budget remains for cleanup", "harness")
        for item in chain:
            if callback := getattr(item, "on_request", None):
                callback()
        for item in chain:
            item.requests_started += 1


def path_segment(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,159}", value):
        raise EvaluationError("protocol_error", "Invalid remote identifier")
    return value


class AgentHTTP:
    def mark_invocation(self):
        self.invocation_started = time.monotonic()
        self.first_text_ms = None
        self.event_cursor, self.event_digests, self.remote_trace_partial = 0, {}, False
        self.queued_ms, self.queued_since = 0, None

    def record_remote_event(self, event):
        """Never accept the remote collector's claimed authority or reasoning."""
        kind, payload = event['type'], event['payload']
        if kind in {'text.delta', 'assistant.delta', 'assistant.message', 'agent.message'}:
            text = payload.get('text', payload.get('delta', ''))
            if not isinstance(text, str): raise EvaluationError('protocol_error', 'Remote visible text must be text')
            if text and getattr(self, 'first_text_ms', None) is None and hasattr(self, 'invocation_started'):
                self.first_text_ms = round((time.monotonic() - self.invocation_started) * 1000, 3)
            if self.recorder:
                self.recorder.emit('remote.text', 'target_reported', {'remote_seq': event['seq'], 'message_id': payload.get('message_id') or self.current_request_id, 'request_id': payload.get('request_id') or self.current_request_id, 'text': text, 'delta': kind.endswith('delta')})
        elif self.recorder:
            public = kind in {'tool.start', 'tool.result', 'tool.effect', 'status', 'heartbeat', 'error'}
            self.recorder.emit('remote.' + kind if public else 'remote.unsupported', 'target_reported', {'remote_seq': event['seq'], 'data': payload} if public else {'remote_seq': event['seq'], 'event_type': kind, 'payload_sha256': digest(payload)})

    def collect_events(self):
        if self.target['adapter'] != 'http_standard' or not self.caps.get('tool_events') or not self.snapshot: return
        from iatest.evaluation.runtime_contracts import validate_runtime
        if not hasattr(self, 'event_cursor'): self.mark_invocation()
        try:
            for _ in range(16):
                page = self.http('GET', self.api + '/runs/' + path_segment(self.snapshot['run_id']) + '/events?after=' + str(self.event_cursor))
                if page['status_code'] != 200: raise EvaluationError('protocol_error', 'Advertised event endpoint is unavailable')
                value = validate_runtime('remote_event_page', page['json'])
                for key in ('trial_id', 'session_id'):
                    if key in value and value[key] != self.request[key]: raise EvaluationError('protocol_error', 'Cross-trial event page')
                if value.get('run_id', self.snapshot['run_id']) != self.snapshot['run_id']: raise EvaluationError('protocol_error', 'Event run identity differs')
                prior = self.event_cursor
                for event in value['events']:
                    for key in ('trial_id', 'session_id'):
                        if key in event and event[key] != self.request[key]: raise EvaluationError('protocol_error', 'Cross-trial event')
                    seq, sha = event['seq'], digest(event)
                    if seq in self.event_digests:
                        if self.event_digests[seq] != sha: raise EvaluationError('protocol_error', 'Conflicting repeated event sequence')
                        continue
                    if seq <= self.event_cursor: raise EvaluationError('protocol_error', 'Event cursor regressed')
                    if seq != self.event_cursor + 1: self.remote_trace_partial = True
                    if len(self.event_digests) >= 10000: raise EvaluationError('required_evidence_missing', 'Remote event quota exceeded')
                    self.event_digests[seq] = sha; self.event_cursor = seq
                    self.record_remote_event(event)
                if value['next_seq'] < self.event_cursor or value['has_more'] and value['next_seq'] <= prior:
                    raise EvaluationError('protocol_error', 'Event pagination cannot advance')
                if value['next_seq'] > self.event_cursor: self.remote_trace_partial = True
                self.event_cursor = value['next_seq']
                if not value['has_more']: return
            raise EvaluationError('required_evidence_missing', 'Remote pagination quota exceeded')
        except (ValueError, EvaluationError, httpx.HTTPError) as exc:
            self.remote_trace_partial = True
            if self.recorder: self.recorder.emit('remote_trace.gap', 'framework_observed', {'reason': str(exc)[:500], 'after_seq': self.event_cursor})

    def __init__(self, root, project, target, control, *, recorder=None):
        if target["adapter"] not in {"http_standard", "http_mapping"}:
            raise ValueError("This target adapter is not available; select an HTTP adapter")
        self.root, self.project, self.target, self.control = root, project, target, control
        base = target["endpoint"]["base_url"].rstrip("/")
        endpoint_origin(base, allow_http=True)
        self.base = base
        prefix = target["endpoint"].get("api_prefix", "/v1/eval")
        if not prefix.startswith("/") or ".." in prefix.split("/") or prefix.startswith("//") or any(c in prefix for c in "?#\\"):
            raise ValueError("Invalid Agent API prefix")
        self.api = prefix.rstrip("/")
        self.headers, self.secret = resolve(root, target.get("auth", {}).get("connection_ref", ""), base)
        self.executor = HTTPExecutor(NetworkScope(root, project, [base]), control)
        self.recorder = recorder
        if recorder and self.secret:
            recorder.hidden.append(self.secret)
        self.snapshot, self.request, self.remote_session = None, None, None
        self.current_request_id = None
        self.dispatched = False
        self.last_dispatched_request_id = None
        self.submission_state = 'not_dispatched'
        self.caps = dict(target.get("capabilities", {}))
        self.response_bytes = 0
        self.async_mapping = None
        if target['adapter'] == 'http_mapping' and target.get('mapping', {}).get('mode') == 'async':
            from iatest.evaluation.http_mapping import AsyncMapping, validate_mapping
            validate_mapping(target)
            self.async_mapping = AsyncMapping(self)

    def close(self):
        self.executor.close()

    def http(self, method, path, body=None, *, request_id=None, control=None):
        if not path.startswith("/") or path.startswith("//") or ".." in urlsplit(path).path.split("/"):
            raise ValueError("Agent endpoint path escaped enrolled origin")
        headers = {**self.headers}
        if request_id:
            headers["Idempotency-Key"] = request_id
        spec = {"url": self.base + path, "method": method, "expected_status": [200, 201, 202, 204, 404, 409], "follow_redirects": False, "timeout_seconds": 10}
        if body is not None:
            spec["json"] = body
        executor = self.executor
        if control is not None:
            charge_cleanup(self.control)
            executor = HTTPExecutor(NetworkScope(self.root, self.project, [self.base]), control)
        try:
            def dispatched():
                if body is not None:
                    # The callback must commit the new input identity before the
                    # HTTP client can send any bytes, including later turns.
                    self.submission_state = 'dispatching'
                    if callback := getattr(self, 'on_submission', None):
                        callback()
                    self.dispatched = True
                    self.last_dispatched_request_id = request_id or self.current_request_id
            row = executor.request(spec, headers=headers, max_bytes=1048576, before_dispatch=dispatched)
        finally:
            if control is not None:
                executor.close()
        self.response_bytes += row["bytes"]
        if row["truncated"] or self.response_bytes > 2097152:
            raise EvaluationError("required_evidence_missing", "Agent response/trace quota exceeded")
        if row["status_code"] in {301, 302, 303, 307, 308}:
            raise EvaluationError("protocol_error", "Agent redirection is not allowed")
        if not row["ok"]:
            raise EvaluationError("rate_limited" if row["status_code"] == 429 else "target_http_error", f"Agent HTTP {row['status_code']}")
        if row["status_code"] != 204:
            try:
                row["json"] = loads(row["text"])
            except ValueError as exc:
                raise EvaluationError("protocol_error", "Invalid Agent JSON") from exc
        return row

    def capabilities(self):
        if self.target["adapter"] == "http_mapping":
            from iatest.evaluation.http_mapping import validate_mapping
            validate_mapping(self.target)
            return self.caps
        row = self.http("GET", self.api + "/capabilities")
        data = row["json"]
        from iatest.evaluation.runtime_contracts import validate_runtime
        try: validate_runtime('capabilities', data)
        except ValueError as exc: raise EvaluationError('protocol_error', str(exc)) from exc
        if not isinstance(data, dict) or data.get("protocol_version") != PROTOCOL:
            raise EvaluationError("protocol_error", "Agent protocol version differs")
        expected = self.target.get("remote_identity")
        if not expected or any(data.get(key) != value for key, value in expected.items()):
            raise EvaluationError("target_version_drift", "Remote Agent identity differs from frozen target")
        caps = data.get("capabilities", {})
        if any(type(value) is not bool for value in caps.values()) or any(caps.get(key, False) != value for key, value in self.caps.items()):
            raise EvaluationError("capability_drift", "Agent capabilities differ from registered target")
        self.caps = caps
        return caps

    def accept(self, snapshot):
        from iatest.evaluation.runtime_contracts import validate_runtime
        try: validate_runtime('run_snapshot', snapshot)
        except ValueError as exc: raise EvaluationError('protocol_error', str(exc)) from exc
        required = {"protocol_version", "run_id", "request_id", "trial_id", "session_id", "snapshot_seq", "status", "output", "input_request", "usage", "error"}
        if not isinstance(snapshot, dict) or set(snapshot) != required or snapshot["protocol_version"] != PROTOCOL:
            raise EvaluationError("protocol_error", "Invalid RunSnapshot fields")
        for key in ("run_id", "request_id", "trial_id", "session_id"):
            path_segment(snapshot[key])
        if type(snapshot["snapshot_seq"]) is not int or snapshot["snapshot_seq"] < 0 or snapshot["status"] not in TRANSITIONS:
            raise EvaluationError("protocol_error", "Invalid snapshot sequence/status")
        if self.request and any(snapshot[key] != self.request[key] for key in ("trial_id", "session_id")):
            raise EvaluationError("protocol_error", "Cross-trial snapshot")
        if snapshot["request_id"] not in self.accepted_request_ids:
            raise EvaluationError("protocol_error", "Unknown input submission in snapshot")
        if not isinstance(snapshot["output"], dict) or set(snapshot["output"]) - {"text", "data"}:
            raise EvaluationError("protocol_error", "Invalid Agent output")
        if snapshot["status"] == "awaiting_input":
            request = snapshot["input_request"]
            if not isinstance(request, dict) or not {"id", "kind", "data"} <= set(request) or request["kind"] not in {"approval", "clarification"}:
                raise EvaluationError("protocol_error", "Invalid input request")
            path_segment(request["id"])
        elif snapshot["input_request"] is not None:
            raise EvaluationError("protocol_error", "Input request outside awaiting_input")
        previous = self.snapshot
        if previous:
            if previous["run_id"] != snapshot["run_id"]:
                raise EvaluationError("protocol_error", "Remote run identity changed")
            if snapshot["snapshot_seq"] < previous["snapshot_seq"]:
                return previous
            if snapshot["snapshot_seq"] == previous["snapshot_seq"] and digest(snapshot) != digest(previous):
                raise EvaluationError("protocol_error", "Same snapshot sequence has different content")
            if snapshot["status"] not in TRANSITIONS[previous["status"]]:
                raise EvaluationError("protocol_error", "Remote terminal state regressed")
        self.snapshot = copy.deepcopy(snapshot)
        if snapshot['request_id'] == self.current_request_id:
            self.submission_state = 'acknowledged'
        if not previous or previous['request_id'] != snapshot['request_id'] or previous['run_id'] != snapshot['run_id']:
            if callback := getattr(self, 'on_submission', None): callback()
        tick = time.monotonic()
        if hasattr(self, 'queued_since'):
            if self.queued_since is not None:
                self.queued_ms += (tick - self.queued_since) * 1000
                self.queued_since = None
            if snapshot['status'] == 'queued': self.queued_since = tick
        if self.recorder and (not previous or digest(snapshot) != digest(previous)):
            self.recorder.emit("agent.output", "target_reported", {**snapshot["output"], 'message_id': snapshot['request_id']})
            if snapshot["status"] == "completed":
                self.recorder.emit("agent.completed", "framework_observed", {"remote_run_id": snapshot["run_id"], "snapshot_seq": snapshot["snapshot_seq"]})
        return self.snapshot

    def start(self, request):
        from iatest.evaluation.runtime_contracts import validate_runtime
        validate_runtime('run_request', request)
        if not hasattr(self, 'invocation_started'): self.mark_invocation()
        self.request = copy.deepcopy(request)
        self.accepted_request_ids = {request["request_id"]}
        self.current_request_id = request["request_id"]
        if self.target["adapter"] == "http_mapping":
            if self.async_mapping:
                return self.async_mapping.submit('start')
            return self.mapped_turn(request["input"]["messages"][-1])
        try:
            row = self.http("POST", self.api + "/runs", request, request_id=request["request_id"])
            return self.accept(row["json"])
        except (httpx.TransportError, EvaluationError) as exc:
            if isinstance(exc, EvaluationError) and exc.code not in {"target_http_error"}:
                raise
            if self.caps.get("request_idempotency") and self.caps.get("request_lookup"):
                found = self.http("GET", self.api + "/requests/" + request["request_id"])
                if found["status_code"] == 200:
                    return self.accept(found["json"])
            raise EvaluationError("dispatch_unknown", "Agent submission may have been accepted; not replaying POST") from exc

    def observe(self):
        if self.target["adapter"] == "http_mapping":
            if self.async_mapping: return self.async_mapping.observe()
            return self.snapshot
        self.control.wait(0.5)
        self.collect_events()
        return self.accept(self.http("GET", self.api + "/runs/" + path_segment(self.snapshot["run_id"]))["json"])

    def send_message(self, message):
        from iatest.evaluation.runtime_contracts import validate_runtime
        validate_runtime('message_request', message)
        if message["input_request_id"] != self.snapshot["input_request"]["id"]:
            raise EvaluationError("protocol_error", "Wrong input request correlation")
        self.accepted_request_ids.add(message["request_id"])
        self.current_request_id = message["request_id"]
        if self.target["adapter"] == "http_mapping":
            if self.async_mapping:
                return self.async_mapping.submit('message', message=message['message'], input_request_id=message['input_request_id'])
            return self.mapped_turn(message["message"])
        try:
            row = self.http("POST", self.api + "/runs/" + path_segment(self.snapshot["run_id"]) + "/messages", message, request_id=message["request_id"])
            return self.accept(row["json"])
        except httpx.TransportError as exc:
            raise EvaluationError("dispatch_unknown", "User message delivery is unknown") from exc

    def cancel(self):
        if getattr(self, 'async_mapping', None): return self.async_mapping.cancel()
        if not self.snapshot:
            return not self.dispatched
        if self.target["adapter"] == "http_mapping" and not self.has_stopped():
            return False
        if self.snapshot["status"] in TERMINAL:
            return True
        if not self.caps.get("cancel"):
            return False
        cleanup = RunControl(timeout_seconds=5, max_requests=20)
        base = self.api + "/runs/" + path_segment(self.snapshot["run_id"])
        try:
            self.http("POST", base + "/cancel", {}, control=cleanup)
            while True:
                row = self.http("GET", base, control=cleanup)
                state = self.accept(row["json"])
                if state["status"] in TERMINAL:
                    return True
                cleanup.wait(0.2)
        except Exception:
            return False

    def has_stopped(self):
        return bool(self.snapshot and self.snapshot["status"] in TERMINAL and (self.target["adapter"] != "http_mapping" or self.snapshot["request_id"] == self.last_dispatched_request_id))

    def cleanup_session(self):
        if getattr(self, 'async_mapping', None): return self.async_mapping.cleanup()
        if self.dispatched and self.request and self.caps.get("session_cleanup") and self.target["adapter"] == "http_standard":
            row = self.http("DELETE", self.api + "/sessions/" + path_segment(self.request["session_id"]), control=RunControl(timeout_seconds=5, max_requests=1))
            if row['status_code'] != 204:
                raise EvaluationError('cleanup_unconfirmed', 'Agent session cleanup was not confirmed (HTTP ' + str(row['status_code']) + ')')

    def mapped_turn(self, message):
        mapping = self.target["mapping"]
        context = {"input": {"text": message["content"], "context": self.request["input"].get("context", {})}, "remote": {"session_id": self.remote_session}}
        def project(value):
            if isinstance(value, dict) and set(value) == {"$from"}:
                path = "/" + value["$from"].replace(".", "/")
                result = pointer(context, path)
                if result is MISSING:
                    raise ValueError("Missing HTTP mapping input")
                return result
            if isinstance(value, dict):
                return {key: project(child) for key, child in value.items()}
            if isinstance(value, list):
                return [project(child) for child in value]
            return value
        row = self.http(mapping.get("method", "POST"), mapping["path"], project(mapping["request"]))
        response = mapping["response"]
        output = pointer(row["json"], response["text"])
        if not isinstance(output, str):
            raise EvaluationError("protocol_error", "Mapped answer is missing or not text")
        if response.get("remote_session_id"):
            self.remote_session = pointer(row["json"], response["remote_session_id"])
            if self.remote_session is MISSING or not isinstance(self.remote_session, str):
                raise EvaluationError("protocol_error", "Mapped conversation ID missing")
        snapshot = {"protocol_version": PROTOCOL, "run_id": "mapped-" + self.request["trial_id"], "request_id": self.current_request_id, "trial_id": self.request["trial_id"], "session_id": self.request["session_id"], "snapshot_seq": (self.snapshot or {}).get("snapshot_seq", 0) + 1, "status": "completed", "output": {"text": output, "data": row["json"].get("data", {}) if isinstance(row["json"], dict) else {}}, "input_request": None, "usage": pointer(row["json"], response["usage"], None) if response.get("usage") else None, "error": None}
        return self.accept(snapshot)
