"""Atomic suite/trial evidence accounting and durable per-trial observations."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import threading
import time

from iatest.core.files import private_permissions
from iatest.core.redaction import redact, secret_scope
from iatest.evaluation.contracts import canonical
from iatest.evaluation.storage import now
from iatest.execution.control import RunCancelled, RunControl


class EvaluationError(RuntimeError):
    def __init__(self, code, message, owner="target"):
        self.code, self.owner = code, owner
        super().__init__(message)


@dataclass
class EvidenceBudget:
    maximum: int = 67108864
    used: int = 0
    exhausted: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)

    def charge(self, count):
        with self.lock:
            if self.used + count > self.maximum:
                self.exhausted = True
                raise EvaluationError("evidence_budget_exhausted", "Suite evidence budget exhausted", "harness")
            self.used += count


class Recorder:
    def __init__(self, directory: Path, trial_id, budget, *, maximum=2097152, secrets=()):
        self.directory, self.trial_id, self.budget = directory, trial_id, budget
        directory.mkdir(parents=True, exist_ok=True)
        private_permissions(directory)
        self.maximum, self.used, self.hidden = maximum, 0, list(secrets)
        self.terminal_reserve = min(16384, max(4096, maximum // 4))
        if self.terminal_reserve > maximum:
            raise EvaluationError("required_evidence_missing", "Trial budget cannot hold a terminal record", "harness")
        budget.charge(self.terminal_reserve)
        self.used = self.terminal_reserve
        self.events, self.partial, self.lock = [], False, threading.RLock()
        self.started = time.monotonic()
        self.path = directory / "trajectory.jsonl"

    def emit(self, kind, authority, payload):
        if authority not in {"framework_observed", "gateway_observed", "target_reported"}:
            raise ValueError("Invalid collector authority")
        with self.lock, secret_scope(self.hidden):
            event = {"schema_version": 1, "trial_id": self.trial_id, "observed_seq": len(self.events) + 1, "type": kind, "authority": authority, "observed_at": now(), "elapsed_ms": round((time.monotonic() - self.started) * 1000, 3), "payload": redact(payload)}
            raw = canonical(event) + b"\n"
            if self.used + len(raw) > self.maximum:
                self.partial = True
                raise EvaluationError("required_evidence_missing", "Trial observation quota exceeded", "harness")
            try:
                self.budget.charge(len(raw))
            except EvaluationError:
                self.partial = True
                raise
            with self.path.open("ab") as handle:
                handle.write(raw)
                handle.flush()
            private_permissions(self.path)
            self.used += len(raw)
            self.events.append(event)
            return event

    def safe(self, value):
        with secret_scope(self.hidden):
            return redact(value)

    def charge_document(self, value):
        self.charge_bytes(len(canonical(value)) + 1)

    def charge_bytes(self, count):
        with self.lock:
            if self.used + count > self.maximum:
                self.partial = True
                raise EvaluationError("required_evidence_missing", "Trial document quota exceeded", "harness")
            self.budget.charge(count)
            self.used += count

    def terminal(self, value):
        size = len(canonical(value)) + 1
        if size <= self.terminal_reserve:
            return value
        try:
            self.charge_bytes(size - self.terminal_reserve)
            return value
        except EvaluationError:
            compact = {key: child for key, child in value.items() if key not in {"checks", "metric_results", "error", "cleanup_error"}}
            compact["metric_results_summary"] = [{"metric_id": m["metric_id"], "status": m["status"], "raw_value": m["raw_value"], "unknown": m["unknown"]} for m in value.get("metric_results", [])]
            checks = value.get("checks", [])
            compact["checks_summary"] = {status: sum(c["status"] == status for c in checks if c["required"]) for status in ("passed", "failed", "not_observed", "error")}
            compact["hard_failures"] = [c["id"] for c in checks if c["hard"] and c["status"] == "failed"][:20]
            compact["checks"] = []
            compact["evidence_details_omitted"] = True
            compact["required_evidence_coverage"] = 0
            if compact["quality_verdict"] != "failed":
                compact["quality_verdict"] = "inconclusive"
                if compact["gate_verdict"] not in {"not_evaluated", "failed"}:
                    compact["gate_verdict"] = "inconclusive"
            if len(canonical(compact)) + 1 > self.terminal_reserve:
                raise EvaluationError("required_evidence_missing", "Terminal metadata exceeds reserved quota", "harness")
            return compact

    def copy_events(self):
        with self.lock:
            return list(self.events)


def classify_error(exc, *, phase='unknown'):
    if isinstance(exc, EvaluationError):
        error = {"owner": exc.owner, "code": exc.code, "message": str(exc)}
    elif isinstance(exc, RunCancelled):
        error = {"owner": "harness", "code": "timeout" if "时限" in str(exc) else "cancelled", "message": str(exc)}
    else:
        error = {"owner": "harness", "code": "harness_error", "message": f"{type(exc).__name__}: {exc}"}
    # This is a recovery classification, never permission to replay a task.
    retryability = 'never'
    if error['code'] in {'dispatch_unknown', 'execution_unknown'} or phase in {'invoking', 'observing', 'quiescing', 'snapshotting', 'cleanup'}:
        retryability = 'after_reconciliation'
    elif phase in {'planned', 'preparing'} and error['code'] != 'cancelled':
        retryability = 'new_attempt_after_fix'
    error['message'] = error['message'][:2000]
    return {**error, 'phase': phase, 'retryability': retryability}


class HierarchicalControl(RunControl):
    accounts_requests_locally = True
    def request(self):
        self.check()
        with self.request_lock:
            if self.max_requests is not None and self.requests_started >= self.max_requests:
                self.request_exhausted = True
                raise RunCancelled("请求预算耗尽")
            if self.request_parent:
                self.request_parent.request()
            if callback := getattr(self, "on_request", None):
                callback()
            self.requests_started += 1

    def request_count(self):
        return self.requests_started
