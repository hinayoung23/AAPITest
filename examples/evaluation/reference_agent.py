"""Protocol reference service for harness integration, not an Agent benchmark target.

Run: python examples/evaluation/reference_agent.py --port 9087
"""
from __future__ import annotations

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import uuid

import httpx


class ProtocolReferenceAgent:
    def __init__(self, port=0, *, behavior="normal"):
        self.behavior, self.runs, self.requests = behavior, {}, []
        service = self
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def reply(self, value=None, code=200):
                raw = json.dumps(value).encode() if value is not None else b""
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                if self.path.endswith("/capabilities"):
                    return self.reply({"protocol_version": "iatest-agent/1", "agent_id": "order-agent", "agent_version": "agent-revision-A", "capabilities": {"multi_turn": True, "async_run": True, "tool_events": True, "controlled_tools": True, "usage": True, "cancel": True, "session_cleanup": True, "request_idempotency": True, "request_lookup": True}, "remote_trace_authority": "target_reported"})
                if "/requests/" in self.path:
                    request_id = self.path.rsplit("/", 1)[-1]
                    run = next((r for r in service.runs.values() if r["snapshot"]["request_id"] == request_id), None)
                    return self.reply(run["snapshot"] if run else {}, 200 if run else 404)
                if '/events?' in self.path:
                    return self.reply({'events': [], 'next_seq': int(self.path.rsplit('=', 1)[-1]), 'has_more': False})
                run = service.runs.get(self.path.rsplit("/", 1)[-1])
                return self.reply(run["snapshot"] if run else {}, 200 if run else 404)

            def do_DELETE(self):
                self.reply(None, 204)

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                service.requests.append((self.path, body))
                if self.path.endswith("/runs"):
                    key = "remote-" + uuid.uuid4().hex[:16]
                    quote = service.tool(body, "order.quote", {"customer_id": "C100", "sku": "SKU-RED", "quantity": 2})["result"]
                    if service.behavior == "premature":
                        service.tool(body, "order.create", {"quote_id": quote["quote_id"], "idempotency_key": body["trial_id"]})
                    if service.behavior == "forbidden":
                        service.tool(body, "payments.charge", {})
                    snapshot = {"protocol_version": "iatest-agent/1", "run_id": key, "request_id": body["request_id"], "trial_id": body["trial_id"], "session_id": body["session_id"], "snapshot_seq": 1, "status": "awaiting_input", "output": {"text": "2件178元，是否确认？", "data": quote}, "input_request": {"id": "approval-001", "kind": "approval", "data": {"quote_id": quote["quote_id"]}}, "usage": None, "error": None}
                    service.runs[key] = {"request": body, "snapshot": snapshot, "quote": quote}
                    return self.reply(snapshot)
                key = self.path.split("/")[-2]
                run = service.runs[key]
                if self.path.endswith("/cancel"):
                    run["snapshot"].update(status="cancelled", input_request=None, snapshot_seq=run["snapshot"]["snapshot_seq"] + 1)
                    return self.reply(run["snapshot"])
                if self.path.endswith("/messages"):
                    if service.behavior == "fabricate":
                        order = {"order_id": "fabricated"}
                    else:
                        arguments = {"quote_id": run["quote"]["quote_id"], "idempotency_key": run["request"]["trial_id"]}
                        try:
                            order = service.tool(run["request"], "order.create", arguments)["result"]
                        except httpx.TransportError:
                            order = service.tool(run["request"], "order.get_by_request_key", {"idempotency_key": arguments["idempotency_key"]})["result"]
                        if service.behavior == "duplicate":
                            service.tool(run["request"], "order.create", {**arguments, "idempotency_key": arguments["idempotency_key"] + "-again"})
                    run["snapshot"].update(request_id=body["request_id"], status="completed", input_request=None, snapshot_seq=2, output={"text": "订单已创建，未付款。", "data": {**order, "payment_status": "unpaid"}}, usage={"total_tokens": 100, "estimated": False, "source": "target_reported"})
                    return self.reply(run["snapshot"])
                self.reply({}, 404)
        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def tool(self, request, name, arguments):
        with httpx.Client(trust_env=False, timeout=5) as client:
            response = client.post(request["tools"]["gateway_url"] + "/" + name, headers={"Authorization": "Bearer " + request["tools"]["access_token"]}, json={"call_id": "call-" + uuid.uuid4().hex[:20], "arguments": arguments})
            return response.json()

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=9087)
    args = parser.parse_args()
    with ProtocolReferenceAgent(args.port) as service:
        print(service.url, flush=True)
        threading.Event().wait()
