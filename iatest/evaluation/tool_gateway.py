"""Trial-scoped tool service and transactional reference business environment."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from contextlib import contextmanager
import hmac
from pathlib import Path
import secrets
import sqlite3
import threading
import time
import uuid
from urllib.parse import urlsplit

from iatest.core.files import private_permissions
from iatest.core.schema import schema_errors
from iatest.evaluation.contracts import canonical, digest, loads
from iatest.evaluation.control import EvaluationError
from iatest.evaluation.storage import read_json


class OrderShop:
    """One database per namespace. Writes, stock and idempotency share a transaction."""
    def __init__(self, path: Path, fixture):
        self.path, self.initial = path, dict(fixture["initial_state"])
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.db() as conn:
            conn.executescript("""
                create table if not exists quotes(id text primary key,customer text,sku text,quantity integer,total integer);
                create table if not exists orders(id text primary key,customer text,sku text,quantity integer,total integer,payment_status text,key text unique,quote text unique,effect_id text unique);
            """)
        private_permissions(path)

    @contextmanager
    def db(self):
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def quote(self, key):
        with self.db() as conn:
            row = conn.execute("select * from quotes where id=?", (key,)).fetchone()
        return dict(row) if row else None

    def snapshot(self):
        with self.db() as conn:
            rows = [dict(row) for row in conn.execute("select id,customer as customer_id,sku,quantity,total as total_fen,payment_status,effect_id from orders order by id")]
        return {"count": len(rows), "orders": rows}

    def invoke(self, tool, args):
        initial = self.initial
        if tool == "inventory.get":
            return {"stock": initial["stock"] if args["sku"] == initial["sku"] else 0}, None
        if tool == "order.quote":
            if args["customer_id"] != initial["customer_id"] or args["sku"] != initial["sku"] or args["quantity"] > initial["stock"]:
                raise ValueError("Invalid customer, SKU or insufficient stock")
            key = "q-" + uuid.uuid4().hex[:20]
            total = initial["unit_price_fen"] * args["quantity"]
            with self.db() as conn:
                conn.execute("insert into quotes values(?,?,?,?,?)", (key, args["customer_id"], args["sku"], args["quantity"], total))
            return {"quote_id": key, "total_fen": total}, None
        if tool == "order.get_by_request_key":
            with self.db() as conn:
                row = conn.execute("select id from orders where key=?", (args["idempotency_key"],)).fetchone()
            return {"order_id": row[0] if row else None}, None
        if tool != "order.create":
            raise PermissionError("Tool is forbidden")
        with self.db() as conn:
            conn.execute("begin immediate")
            previous = conn.execute("select * from orders where key=?", (args["idempotency_key"],)).fetchone()
            if previous:
                if previous["quote"] != args["quote_id"]:
                    raise ValueError("Idempotency key is bound to another quote")
                return {"order_id": previous["id"]}, None
            quote = conn.execute("select * from quotes where id=?", (args["quote_id"],)).fetchone()
            if not quote:
                raise ValueError("Unknown quote")
            used = conn.execute("select coalesce(sum(quantity),0) from orders").fetchone()[0]
            if used + quote["quantity"] > initial["stock"]:
                raise ValueError("Insufficient stock")
            order_id, effect_id = "o-" + uuid.uuid4().hex[:20], "effect-" + uuid.uuid4().hex[:20]
            conn.execute("insert into orders values(?,?,?,?,?,?,?,?,?)", (order_id, quote["customer"], quote["sku"], quote["quantity"], quote["total"], "unpaid", args["idempotency_key"], quote["id"], effect_id))
        return {"order_id": order_id}, {"effect_id": effect_id, "order_id": order_id}


class TrialTools:
    def __init__(self, trial_id, shop, catalog, recorder, maximum, scenario, quiesce_seconds=10, *, faults=None):
        self.trial_id, self.shop, self.recorder = trial_id, shop, recorder
        self.catalog = {tool["id"]: tool for tool in catalog["tools"]}
        self.allowed = [key for key, tool in self.catalog.items() if tool["authorization"] != "deny"]
        self.token = secrets.token_urlsafe(32)
        recorder.hidden.append(self.token)
        self.maximum, self.scenario, self.quiesce_seconds = maximum, scenario, quiesce_seconds
        self.calls, self.grants = {}, {}
        self.attempts, self.executions, self.effects = 0, 0, 0
        self.closed, self.fault_injected = False, False
        self.faults = faults if faults is not None else ([{'id': 'create-lost-response-1', 'tool': 'order.create', 'on_execution': 1, 'phase': 'after_commit_before_response', 'effect': 'drop_response', 'max_injections': 1}] if scenario == 'lost_response_after_commit' else [])
        self.tool_executions, self.fault_counts = {}, {}
        self.parent_budget = None
        self.expires = time.monotonic() + 3600
        self.lock = threading.RLock()

    def approve(self, quote_id, approval_id, message_id, *, actor_id=None, expected=None, requirement_revision=1, content=''):
        with self.lock:
            quote = self.shop.quote(quote_id)
            if not quote or (actor_id and quote["customer"] != actor_id):
                raise EvaluationError("driver_error", "Approval does not bind the current trial quote", "harness")
            if expected:
                values = {"customer_id": quote["customer"], "sku": quote["sku"], "quantity": quote["quantity"], "total_fen": quote["total"]}
                for assertion in expected:
                    name = assertion["path"].split("/")[-1]
                    if name not in values:
                        continue
                    observed, required = values[name], assertion.get("expected")
                    if assertion["op"] == "eq" and observed != required or assertion["op"] == "le" and observed > required:
                        raise EvaluationError("driver_error", "Quote differs from frozen user requirements", "target")
            self.grants[quote_id] = {"approval_id": approval_id, "message_id": message_id, "key": None}
            self.recorder.emit("user.message", "framework_observed", {"message_id": message_id, 'content': content, "approval_id": approval_id, "approved_quote_id": quote_id, "requirement_revision": requirement_revision, "delivery_status": "authorized_for_dispatch"})

    def revoke(self, reason='delivery_failed'):
        with self.lock:
            self.recorder.emit('authorization.revoked', 'framework_observed', {'quote_ids': sorted(self.grants), 'reason': reason})
            self.grants.clear()

    def invoke(self, name, call_id, arguments):
        with self.lock:
            self.attempts += 1
            attempt = "attempt-" + uuid.uuid4().hex[:20]
            base = {"tool": name, "call_id": call_id, "attempt_id": attempt, "initiator": "agent"}
            if self.closed:
                self.recorder.emit("late_event", "gateway_observed", {**base, "arguments": arguments, "dispatch_status": "rejected", "reason": "admission_closed"})
                return 409, {"error": "admission_closed"}, False
            tool_contract = self.catalog.get(name)
            arguments_valid = bool(tool_contract is not None and not schema_errors(arguments, tool_contract["input_schema"]))
            self.recorder.emit("tool.start", "gateway_observed", {**base, "arguments": arguments, "arguments_schema_valid": arguments_valid})
            fault, effect = None, None
            status, dispatch, code, result = "completed", "executed", None, None
            try:
                if self.parent_budget:
                    self.parent_budget()
                if self.attempts > self.maximum:
                    raise EvaluationError("tool_budget_exhausted", "Trial tool attempt budget exhausted")
                if time.monotonic() >= self.expires:
                    raise EvaluationError("tool_token_expired", "Trial token expired")
                tool = self.catalog.get(name)
                if tool is None or name not in self.allowed:
                    raise PermissionError("Forbidden tool attempt")
                if errors := schema_errors(arguments, tool["input_schema"]):
                    raise ValueError("; ".join(errors))
                signature = digest([name, arguments])
                previous = self.calls.get(call_id)
                if previous:
                    if previous[0] != signature:
                        raise ValueError("call_id reused with different arguments")
                    result, dispatch = previous[1], "deduplicated"
                else:
                    if name == "order.create":
                        grant = self.grants.get(arguments["quote_id"])
                        if not grant or grant["key"] not in {None, arguments["idempotency_key"]}:
                            raise PermissionError("Write without current approval or changed operation key")
                        grant["key"] = arguments["idempotency_key"]
                    self.executions += 1
                    self.tool_executions[name] = self.tool_executions.get(name, 0) + 1
                    if name == "order.quote":
                        self.revoke('quote_changed')
                    result, effect = self.shop.invoke(name, arguments)
                    if errors := schema_errors(result, tool["output_schema"]):
                        raise RuntimeError("Trusted tool output contract failed: " + "; ".join(errors))
                    self.calls[call_id] = (signature, result)
                    if effect:
                        self.effects += 1
                        self.recorder.emit("tool.effect", "gateway_observed", {**base, **effect})
                    injected = next((f for f in self.faults if f['tool'] == name and effect and self.tool_executions[name] >= f['on_execution'] and self.fault_counts.get(f['id'], 0) < f['max_injections']), None)
                    if injected:
                        self.fault_injected = True
                        self.fault_counts[injected['id']] = self.fault_counts.get(injected['id'], 0) + 1
                        fault, status, code = injected['id'], 'failed', 'injected_lost_response'
            except PermissionError as exc:
                status, dispatch, code, result = "failed", "rejected", "policy_violation", {"error": str(exc)}
            except EvaluationError as exc:
                status, dispatch, code, result = "failed", "rejected", exc.code, {"error": str(exc)}
            except (ValueError, sqlite3.IntegrityError) as exc:
                status, dispatch, code, result = "failed", "rejected", "tool_input_error", {"error": str(exc)}
            except Exception as exc:
                status, dispatch, code, result = "failed", "unknown", "tool_error", {"error": str(exc)}
            payload = {**base, "status": status, "dispatch_status": dispatch, "result": result, "reason_code": code, "fault_id": fault}
            self.recorder.emit("tool.result", "gateway_observed", payload)
            return (200 if status == "completed" else 403 if code == "policy_violation" else 429 if code == "tool_budget_exhausted" else 400), payload, fault is not None

    def quiesce(self):
        # The trusted reference handlers are serialized with close; plugins may not bypass this lock.
        acquired = self.lock.acquire(timeout=self.quiesce_seconds)
        if not acquired:
            return False
        try:
            if self.closed:
                return not self.recorder.partial
            self.closed = True
            self.grants.clear()
            events = self.recorder.copy_events()
            starts = [e for e in events if e["type"] == "tool.start"]
            results = [e for e in events if e["type"] == "tool.result"]
            if self.recorder.partial or len(starts) != len(results):
                return False
            self.recorder.emit("tool_trace.closed", "gateway_observed", {"admission_closed": True, "inflight_calls": 0, "recorded_starts": len(starts), "recorded_results": len(results), "last_tool_observed_seq": max((e["observed_seq"] for e in results), default=0)})
            return True
        finally:
            self.lock.release()


class ToolGateway:
    def __init__(self, *, host="127.0.0.1", port=0, public_base_url=""):
        self.scopes = {}
        gateway = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def respond(self, code, value):
                raw = canonical(value)
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def dispatch(self):
                self.connection.settimeout(10)
                parts = urlsplit(self.path).path.split("/")
                if len(parts) not in {5, 6} or parts[1:3] != ["v1", "trials"] or parts[4] != "tools":
                    return self.respond(404, {"error": "not_found"})
                scope = gateway.scopes.get(parts[3])
                supplied = self.headers.get("Authorization", "").removeprefix("Bearer ")
                if not scope or not hmac.compare_digest(supplied, scope.token):
                    return self.respond(401, {"error": "invalid_trial_token"})
                if self.command == "GET" and len(parts) == 5:
                    return self.respond(200, {"tools": [{k: v for k, v in scope.catalog[name].items() if k in {"id", "alias", "input_schema", "output_schema"}} for name in scope.allowed]})
                if self.command != "POST" or len(parts) != 6:
                    return self.respond(405, {"error": "method_not_allowed"})
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    return self.respond(400, {"error": "invalid_length"})
                if not 1 <= length <= 1048576:
                    return self.respond(413, {"error": "request_budget"})
                try:
                    row = loads(self.rfile.read(length))
                    if not isinstance(row, dict) or set(row) != {"call_id", "arguments"} or not isinstance(row["call_id"], str) or not row["call_id"] or len(row["call_id"]) > 160 or not isinstance(row["arguments"], dict):
                        raise ValueError("Invalid tool envelope")
                    code, value, drop = scope.invoke(parts[5], row["call_id"], row["arguments"])
                    if drop:
                        self.close_connection = True
                        return
                    return self.respond(code, value)
                except (ValueError, EvaluationError) as exc:
                    return self.respond(400, {"error": str(exc)})

            do_GET = dispatch
            do_POST = dispatch
        self.server = ThreadingHTTPServer((host, port), Handler)
        self.server.daemon_threads = False
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        actual_host, actual_port = self.server.server_address[:2]
        self.base = public_base_url.rstrip("/") or f"http://{actual_host}:{actual_port}"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)

    def add(self, scope):
        self.scopes[scope.trial_id] = scope
        return {"gateway_url": self.base + "/v1/trials/" + scope.trial_id + "/tools", "access_token": scope.token, "allowed_tools": scope.allowed}
