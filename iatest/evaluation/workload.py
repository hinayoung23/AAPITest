"""Persistent single-host task arrivals and rolling, bounded evidence chunks."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
import copy
import math
import random
import threading
import time
import uuid

from iatest.core.config import load_config
from iatest.evaluation.contracts import digest, validate_asset
from iatest.evaluation.control import EvidenceBudget, EvaluationError, HierarchicalControl
from iatest.evaluation.grading import nearest_rank
from iatest.evaluation.service import execute_trial, frozen_value, preflight, unstarted, runtime_metadata
from iatest.evaluation.storage import EvaluationStore, now, read_json, write_json
from iatest.evaluation.tool_gateway import ToolGateway
from iatest.execution.control import RunControl, RunCancelled, handle_interrupt
from iatest.evaluation.schedule import arrival_total, arrival_bounds, scheduled_index, window_intervals, striped_count, decimal, window_count


@contextmanager
def offer_receipt(directory, spec, phase, actor, scheduled, elapsed, evidence):
    if spec['mode'] != 'open_loop':
        yield {}; return
    path = directory / 'offers' / (digest(actor) + '.json')
    if path.exists():
        yield {'duplicate': True}; return
    value = {'arrival_id': actor, 'phase_id': phase['id'], 'measurement': phase['measurement'], 'offered_at': now(), 'scheduled_offset_seconds': scheduled, 'phase_elapsed': elapsed, 'outcome': 'not_dispatched'}
    value['scheduled_at'] = (datetime.fromisoformat(value['offered_at']) - timedelta(seconds=max(0, elapsed-scheduled))).isoformat()
    from iatest.evaluation.contracts import canonical
    try: evidence.charge(2 * len(canonical(value)) + 256)
    except EvaluationError:
        yield {'budget_exhausted': True}; return
    write_json(path, value)
    try:
        yield value
    except BaseException:
        write_json(path, value); raise
    else:
        value['outcome'] = 'admitted' if value.get('trial_id') else 'dropped_local'
        write_json(path, value)


class SharedEvidence(EvidenceBudget):
    def __init__(self, maximum, parent):
        super().__init__(maximum)
        self.parent = parent

    def charge(self, count):
        with self.lock:
            if self.used + count > self.maximum:
                self.exhausted = True
                raise EvaluationError("evidence_budget_exhausted", "Workload chunk evidence exhausted", "harness")
            self.parent.charge(count)
            self.used += count


class PersistentEvidence(EvidenceBudget):
    def __init__(self, maximum, store, session_id, initial):
        super().__init__(maximum, used=initial)
        self.store, self.session_id = store, session_id

    def charge(self, count):
        with self.lock:
            try:
                self.used = self.store.ledger.reserve_counter(self.session_id + ":evidence", count, self.maximum, initial=self.used)
            except EvaluationError:
                self.exhausted = True
                raise


def phase_arrivals(spec, phase, elapsed=None):
    """Striped global arrival indices conserve floor(rate * duration) exactly."""
    total = arrival_total(phase)
    if elapsed is not None:
        total = min(total, int((decimal(max(0, elapsed))*decimal(phase['tasks_per_second'])).to_integral_value(rounding='ROUND_FLOOR')) + 1)
    part = spec.get('distribution_slice', {})
    count, index = part.get('node_count', 1), part.get('node_index', 0)
    return max(0, (total - index + count - 1) // count)


def judge_backlog(store, session_id, open_slots=()):
    pending = sum(bool(s.get('judge_selected')) for s in open_slots)
    for job in store.ledger.list('judge_jobs', 10000):
        if job.get('workload_id') != session_id or job['status'] not in {'queued', 'running'}: continue
        count = job.get('pending_trials')
        if count is None:
            manifest = read_json(store.run_directory(job['id']) / 'manifest.json', 67108864)
            count = sum(s.get('judge_selected', True) for s in manifest['slots'])
        pending += count
    return pending


def advance_clock(state, spec, phase, tick, wall):
    """Account controller gaps without crediting sleep/stalls as healthy time."""
    previous_tick = state.pop('_tick', tick)
    previous_wall = datetime.fromisoformat(state.pop('_wall_tick', wall.isoformat()))
    mono = max(0, tick-previous_tick)
    wall_delta = (wall-previous_wall).total_seconds()
    tolerance = spec['capture'].get('max_controller_gap_seconds', 2)
    discontinuity = abs(wall_delta-mono) > tolerance
    elapsed = max(mono, wall_delta) if discontinuity else mono
    duration = min(elapsed, max(0, phase['duration_seconds']-state['phase_elapsed']))
    gap = mono > tolerance or discontinuity
    state['phase_elapsed'] += elapsed
    if phase['measurement']:
        state['measurement_seconds'] += duration
        state['covered_seconds'] += 0 if gap else duration
        state['monitoring_gap_seconds'] += duration if gap else 0
    state.update(_tick=tick, _wall_tick=wall.isoformat())
    event = {'observed_at': wall.isoformat(), 'phase_id': phase['id'], 'measurement': phase['measurement'], 'elapsed_seconds': elapsed, 'monotonic_seconds': mono, 'wall_seconds': wall_delta, 'measurement_gap_seconds': duration if gap and phase['measurement'] else 0, 'reason': 'clock_discontinuity' if discontinuity else 'controller_stall' if gap else None}
    if gap:
        state['health_gap_events'] = state.get('health_gap_events', 0)+1
        state['health_gaps'] = [*state.get('health_gaps', []), event][-1000:]
        if spec['mode'] == 'open_loop':
            before = state.get('phase_offered', 0)
            missed_until = phase_arrivals(spec, phase, state['phase_elapsed'])
            state['schedule_missed'] += max(0, missed_until-before)
            state['phase_offered'] = max(before, missed_until)
            event['missed_arrivals'] = {'from': before, 'to_exclusive': missed_until}
    return event


def trial_manifest_for_workload(manifest):
    spec = frozen_value(manifest, manifest['root_ref'])
    suite_ref = 'assets/agent/suites/workload-runtime.json'
    suite = {'schema_version': 1, 'id': 'workload-runtime', 'version': spec['version'], 'dataset_ref': spec['dataset_ref'], 'target_refs': spec['target_refs'], 'trials': 1, 'concurrency': spec['max_inflight_remote'], 'trial_budget': spec['trial_budget'], 'purpose': spec['purpose'], 'evaluation_mode': 'active', 'remote_permit_limit': spec['max_inflight_remote'], 'gates': {'success_rate_min': spec['gates'].get('min_cohort_success_rate', .9)}}
    for key in ('case_ids', 'metric_template_ref'):
        if key in spec: suite[key] = spec[key]
    if spec.get('judging', {}).get('mode') == 'advisory':
        suite['judge'] = copy.deepcopy(spec['judging'])
        suite['judge'].pop('max_pending_trials', None)
    value = copy.deepcopy(manifest)
    value['assets'][suite_ref] = {'kind': 'suite', 'sha256': digest(suite), 'version': suite['version'], 'value': suite}
    value['root_ref'] = suite_ref
    value['sha256'] = digest({key: row['sha256'] for key, row in value['assets'].items()})
    return value


def validate_workload(value):
    validate_asset("workload", value)
    part = value.get('distribution_slice', {})
    if part and part['node_index'] >= part['node_count']: raise ValueError('Invalid distributed slice index')
    if len(value["target_refs"]) != 1:
        raise ValueError("Run one frozen target per workload; compare separate sessions")
    if value.get("queue", {}).get("capacity", 0) != 0:
        raise ValueError("This single-host controller supports explicit zero-capacity admission")
    for phase in value["phases"]:
        if not isinstance(phase.get("id"), str) or type(phase.get("measurement")) is not bool:
            raise ValueError("Each workload phase needs id and measurement flag")
        seconds = phase.get("duration_seconds")
        if type(seconds) not in (int, float) or not math.isfinite(seconds) or not 0 < seconds <= 604800:
            raise ValueError("Phase duration must be positive and at most seven days")
        key = "users" if value["mode"] == "closed_loop" else "tasks_per_second"
        count = phase.get(key)
        if type(count) not in (int, float) or not math.isfinite(count) or not 0 < count <= (32 if key == "users" else 1000):
            raise ValueError("Invalid users/task arrival rate")
        if key == "users" and (type(count) is not int or count > value["max_inflight_remote"]):
            raise ValueError("Closed-loop users exceed the remote permit limit")
    chunk = value["chunk"]
    width = value['capture']['window_seconds']
    if sum(window_count(p['duration_seconds'], width) for p in value['phases'] if p['measurement']) > 10000:
        raise ValueError('Measurement window count exceeds the bounded report capacity; increase window_seconds')
    budget = chunk["plan_budget"]
    if not 0 < chunk["admission_seconds"] <= 3480 or not 1 <= chunk["max_trials"] <= 10000:
        raise ValueError("Chunk admission/trial limits exceeded")
    if not 0 < budget["timeout_seconds"] <= 3600 or not 1 <= budget["max_requests"] <= 100000 or not 1 <= budget["max_evidence_bytes"] <= 67108864:
        raise ValueError("Each workload chunk must respect single-plan budgets")
    if value["trial_budget"].get("timeout_ms", 60000) / 1000 + chunk["admission_seconds"] > budget["timeout_seconds"]:
        raise ValueError("Chunk needs sufficient drain time within its plan timeout")
    session = value["session_budget"]
    for key in ("timeout_seconds", "max_trials", "max_http_requests", "max_evidence_bytes", "max_tool_attempts"):
        if type(session.get(key)) not in (int, float) or not math.isfinite(session[key]) or session[key] <= 0:
            raise ValueError("Invalid parent session budget: " + key)
    if session["timeout_seconds"] > 7 * 86400 or session["max_trials"] > 1000000:
        raise ValueError("Single-host session exceeds supported retention bounds")
    judging = value.get('judging', {})
    if judging.get('mode') == 'advisory' and (not judging.get('budget') or 'max_model_calls' not in judging['budget'] or 'max_tokens' not in judging['budget']):
        raise ValueError('Sampled advisory judging needs an explicit independent session AI budget')


def session_action(root, project, session_id, action):
    if action not in {"pause", "cancel", "resume"}:
        raise ValueError("Unknown workload action")
    store = EvaluationStore(root, project)
    session = store.ledger.get("workloads", session_id)
    if not session:
        raise ValueError("Workload session not found")
    if session.get("lifecycle") in {"completed", "cancelled", "timed_out"}:
        raise ValueError("Terminal workload sessions cannot be restarted")
    store.ledger.put("workload_commands", session_id, {"action": action, "requested_at": now()})
    return {"id": session_id, "requested": action}


def run_workload(root, project, reference=None, *, session_id=None, control=None, frozen=None):
    store = EvaluationStore(root, project)
    session_id = session_id or "workload-" + uuid.uuid4().hex[:22]
    directory = store.run_directory(session_id, operation=True)
    previous = store.ledger.get("workloads", session_id)
    if previous:
        if previous["lifecycle"] in {"completed", "cancelled", "timed_out"}:
            raise ValueError("Cannot replay a terminal workload")
        manifest = read_json(directory / "manifest.json", 67108864)
        previous = copy.deepcopy(previous)
        gap = max(0, (datetime.now(UTC) - datetime.fromisoformat(previous["checkpoint_at"])).total_seconds())
        if previous.get("lifecycle") != "queued":
            previous["monitoring_gap_seconds"] += gap
    else:
        manifest = copy.deepcopy(frozen or store.freeze(reference))
        manifest.update(runtime_metadata())
    if manifest.get("implementation_sha256") != runtime_metadata()["implementation_sha256"]:
        raise ValueError("Framework implementation changed; do not mix workload collectors across resumes")
    from iatest.evaluation.service import bind_local_runtime
    bind_local_runtime(root, manifest)
    spec = frozen_value(manifest, manifest["root_ref"])
    validate_workload(spec)
    budget = spec["session_budget"]
    state = previous or {"id": session_id, "resource_ref": reference, "created_at": now(), "phase_index": 0, "phase_elapsed": 0, "elapsed_seconds": 0, "trials_created": 0, "N_planned": sum(phase_arrivals(spec, p) for p in spec["phases"]) if spec["mode"] == "open_loop" else None, "N_offered": 0, "dropped_local": 0, "chunks": [], "http_requests": 0, "tool_attempts": 0, "evidence_bytes": 0, "monitoring_gap_seconds": 0, "measurement_seconds": 0, "covered_seconds": 0, "interrupted": False, "phase_counts": {}, "schedule_missed": 0}
    if not store.ledger.get('operations', session_id): store.operation('workload_session', {'resource_ref': manifest['root_ref']}, operation_id=session_id)
    # Recover only the persistent state; uncertain remote requests retain permits.
    unresolved = [p for p in store.ledger.permits() if p["scope"] == session_id]
    if previous and unresolved:
        raise ValueError("Reconcile existing remote workload trials before resuming; POST requests are never replayed")
    trial_manifest = trial_manifest_for_workload(manifest)
    suite, cases, profiles = preflight(trial_manifest)
    from iatest.evaluation.thresholds import workload_rules
    workload_rules(manifest, spec, profiles)
    target = frozen_value(manifest, spec["target_refs"][0])
    state.pop("_tick", None)
    state.pop('_wall_tick', None)
    state.setdefault("phase_counts", {})
    state.setdefault("schedule_missed", 0)
    state.setdefault("measurement_intervals", [])
    state.setdefault("window_health", {"index": 0, "total": 0, "target_errors": 0, "consecutive_error_windows": 0})
    if spec.get('window_gates'):
        from iatest.evaluation import window_policy
        admissions = [read_json(path) for name in state['chunks'] for path in (store.run_directory(name)/'admissions').glob('*.json')]
        samples = [read_json(path) for path in (directory/'samples').glob('*.json')]
        state['policy_windows'] = window_policy.rebuild(spec, admissions, samples)
    if previous and spec['mode'] == 'open_loop':
        offers = [read_json(p) for p in (directory / 'offers').glob('*.json')]
        for phase in spec['phases']:
            group = [o for o in offers if o['phase_id'] == phase['id']]
            counts = state['phase_counts'].setdefault(phase['id'], {'offered': 0, 'created': 0, 'dropped_local': 0})
            counts['offered'] = max(counts['offered'], len(group))
            counts['dropped_local'] = max(counts['dropped_local'], sum(o['outcome'] == 'dropped_local' for o in group))
            if state['phase_index'] < len(spec['phases']) and spec['phases'][state['phase_index']]['id'] == phase['id'] and group:
                state['phase_offered'] = max(state.get('phase_offered', 0), max(int(o['arrival_id'].rsplit('-', 1)[1]) // spec.get('distribution_slice', {}).get('node_count', 1) + 1 for o in group))
                state['phase_elapsed'] = max(state['phase_elapsed'], max(o['phase_elapsed'] for o in group))
        state['N_offered'] = sum(c['offered'] for c in state['phase_counts'].values())
        state['dropped_local'] = sum(c['dropped_local'] for c in state['phase_counts'].values())
    if previous:
        # A crash can occur after a durable admission but before checkpointing.
        # Never shrink a closed-loop cohort or replay an uncertain admission.
        slots = [s for s in store.ledger.list('slots') if s.get('workload_id') == session_id]
        for phase in spec['phases']:
            admitted_ids = {s['trial_id'] for s in slots if s.get('phase_id') == phase['id']}
            for name in state['chunks']:
                admitted_ids.update(read_json(p)['trial_id'] for p in (store.run_directory(name) / 'admissions').glob('*.json') if read_json(p)['phase_id'] == phase['id'])
            counts = state['phase_counts'].setdefault(phase['id'], {'offered': 0, 'created': 0, 'dropped_local': 0})
            counts['created'] = max(counts['created'], len(admitted_ids))
        for interval in state["measurement_intervals"]:
            if interval.get("end_at") is None:
                interval["end_at"] = previous["checkpoint_at"]
    wall_elapsed = max(state["elapsed_seconds"], (datetime.now(UTC) - datetime.fromisoformat(state["created_at"])).total_seconds())
    for kind, field in (("http", "http_requests"), ("tools", "tool_attempts"), ("evidence", "evidence_bytes"), ("trials", "trials_created")):
        persisted = store.ledger.get("budget_counters", session_id + ":" + kind)
        if persisted:
            state[field] = max(state[field], persisted["used"])
    parent = HierarchicalControl(timeout_seconds=max(.001, budget["timeout_seconds"] - wall_elapsed), max_requests=int(budget["max_http_requests"]), requests_started=state["http_requests"], request_parent=control, cancellation_check=(lambda: bool(control.reason())) if control else None)
    parent.on_request = lambda: store.ledger.reserve_counter(session_id + ":http", 1, int(budget["max_http_requests"]), initial=state["http_requests"])
    evidence = PersistentEvidence(int(budget["max_evidence_bytes"]), store, session_id, state["evidence_bytes"])
    lock = threading.RLock()
    last_checkpoint, started = time.monotonic(), time.monotonic()
    telemetry_last = [0]
    base_elapsed = state["elapsed_seconds"]
    futures, actor_ready = {}, {}
    chunk, chunk_started, chunk_trials = None, 0, 0
    chunk_control, chunk_evidence, chunk_slots = None, None, []
    retiring_chunks = {}
    stop_reason = None
    drain_started = None
    write_json(directory / "manifest.json", manifest, immutable=True)

    def tool_attempt():
        with lock:
            try:
                state["tool_attempts"] = store.ledger.reserve_counter(session_id + ":tools", 1, budget["max_tool_attempts"], initial=state["tool_attempts"])
            except EvaluationError:
                parent.cancelled.set()
                raise EvaluationError("tool_budget_exhausted", "Parent workload tool budget exhausted", "harness")

    def checkpoint():
        with lock:
            if time.monotonic() - telemetry_last[0] >= 1:
                telemetry = {"observed_at": now(), "active_local_tasks": len(futures), "remote_permits": len([p for p in store.ledger.permits() if p["scope"] == session_id]), "queue_backlog": 0, "judge_backlog": state.get('judge_backlog', 0), "evidence_bytes": evidence.used}
                try:
                    import resource
                    import sys
                    usage = resource.getrusage(resource.RUSAGE_SELF)
                    telemetry.update(cpu_user_seconds=usage.ru_utime, cpu_system_seconds=usage.ru_stime, rss_high_water_kib=usage.ru_maxrss / (1024 if sys.platform == "darwin" else 1), threads=threading.active_count())
                except ImportError:
                    telemetry["process_resources"] = "unavailable"
                from iatest.evaluation.contracts import canonical
                raw = canonical(telemetry) + b"\n"
                try:
                    evidence.charge(len(raw))
                    with (directory / "telemetry.jsonl").open("ab") as handle:
                        handle.write(raw)
                except EvaluationError:
                    state["telemetry_status"] = "budget_exhausted"
                telemetry_last[0] = time.monotonic()
            stamp = now()
            elapsed = max(state['elapsed_seconds'], base_elapsed+time.monotonic()-started, (datetime.fromisoformat(stamp)-datetime.fromisoformat(state['created_at'])).total_seconds())
            state.update(checkpoint_at=stamp, elapsed_seconds=elapsed, http_requests=parent.request_count(), evidence_bytes=evidence.used)
            store.ledger.put("workloads", session_id, state)
            write_json(directory / "checkpoint.json", state)
            if state['lifecycle'] == 'running':
                store.save_operation(session_id, {'lifecycle': 'running', 'state': 'running', 'child_run_ids': state['chunks']})

    def close_measurement():
        for interval in state["measurement_intervals"]:
            if interval.get("end_at") is None:
                interval["end_at"] = now()

    def seal_retired():
        active = {info[0]["run_id"] for info in futures.values()}
        for name, record in list(retiring_chunks.items()):
            if name in active:
                continue
            write_json(store.run_directory(name) / "summary.json", {"run_id": name, "workload_id": session_id, "trials": len(record["slots"]), "admission_closed_at": record["admission_closed_at"], "closed_at": now(), "evidence_bytes": record["evidence"].used}, immutable=True)
            rows = [read_json(store.run_directory(name) / 'trials' / s['trial_id'] / 'result.json') for s in record['slots'] if (store.run_directory(name) / 'trials' / s['trial_id'] / 'result.json').exists()]
            write_json(store.run_directory(name) / 'report.json', {'schema_version': 1, 'run_id': name, 'workload_id': session_id, 'lifecycle': 'completed', 'gate_verdict': 'not_evaluated', 'targets': [], 'trials': rows}, immutable=True)
            if spec.get('judging', {}).get('mode') == 'advisory' and any(s.get('judge_selected') for s in record['slots']):
                store.ledger.put('judge_jobs', name, {'id': name, 'status': 'queued', 'workload_id': session_id, 'pending_trials': sum(bool(s.get('judge_selected')) for s in record['slots']), 'submitted_at': now()})
            del retiring_chunks[name]

    def finish_chunk():
        if chunk:
            sealed = {**trial_manifest, "run_id": chunk, "slots": chunk_slots, "created_at": now(), "workload_id": session_id}
            write_json(store.run_directory(chunk) / "manifest.json", sealed, immutable=True)
            retiring_chunks[chunk] = {"slots": chunk_slots, "evidence": chunk_evidence, "admission_closed_at": now()}
            seal_retired()

    def start_chunk(tick):
        nonlocal chunk, chunk_started, chunk_trials, chunk_slots, chunk_control, chunk_evidence
        finish_chunk()
        chunk = "eval-chunk-" + uuid.uuid4().hex[:22]
        chunk_started, chunk_trials, chunk_slots = tick, 0, []
        state['chunks'].append(chunk)
        chunk_control = HierarchicalControl(timeout_seconds=spec['chunk']['plan_budget']['timeout_seconds'], max_requests=spec['chunk']['plan_budget']['max_requests'], request_parent=parent, cancellation_check=lambda: bool(parent.reason()))
        chunk_evidence = SharedEvidence(spec['chunk']['plan_budget']['max_evidence_bytes'], evidence)
        try:
            chunk_evidence.charge(2 * len(__import__('json').dumps(trial_manifest).encode()) + 2048)
        except EvaluationError:
            state['chunks'].remove(chunk)
            chunk = None
            return False
        write_json(store.run_directory(chunk) / 'frozen-assets.json', trial_manifest, immutable=True)
        checkpoint()
        return True

    config = load_config(root)["evaluation"]["gateway"]
    state["lifecycle"] = "running"
    store.ledger.put("workload_commands", session_id, {"action": "running", "requested_at": now()})
    with store.ledger.lease("workload:" + session_id) as lost, handle_interrupt(parent), ToolGateway(host=config["bind_host"], port=config["port"], public_base_url=config["public_base_url"]) as gateway, ThreadPoolExecutor(max_workers=spec["max_inflight_remote"], thread_name_prefix="iatest-workload") as pool:
        checkpoint()
        while True:
            tick = time.monotonic()
            health = state["window_health"]
            health_index = int((base_elapsed + tick - started) / spec["capture"].get("window_seconds", 300))
            if health_index != health["index"]:
                bad = health["total"] > 0 and health["target_errors"] == health["total"]
                health["consecutive_error_windows"] = health["consecutive_error_windows"] + 1 if bad and health_index == health["index"] + 1 else 0
                health.update(index=health_index, total=0, target_errors=0)
                maximum = spec.get("stop", {}).get("max_consecutive_target_error_windows", 3)
                if health["consecutive_error_windows"] >= maximum:
                    stop_reason = "consecutive_target_error_windows"
            for future, info in list(futures.items()):
                if not future.done():
                    continue
                slot, actor = info
                try:
                    row = future.result()
                except Exception as exc:
                    from iatest.evaluation.trial_outcomes import retain_trial_failure
                    row = retain_trial_failure(store,slot,exc,purpose=spec['purpose'])
                sample = {"trial_id": slot["trial_id"], "case_id": slot["case_id"], "phase_id": slot["phase_id"], "measurement": slot["measurement"], "quality_verdict": row["quality_verdict"], "critical_rules": row.get("critical_rules", []), "required_evidence_coverage": row.get("required_evidence_coverage", 0), "safety": row.get("safety", {}), "latency_ms": row.get("metrics", {}).get("agent_e2e_ms"), "remote_status": row.get("execution", {}).get("remote_status"), "reason_code": row.get("execution", {}).get("reason_code"), "completed_at": row.get("execution", {}).get("completed_observed_at", now()), "elapsed_seconds": base_elapsed + tick - started}
                sample.update(invoked_at=row.get('execution', {}).get('invoked_at'), invocation_observed_until=row.get('execution', {}).get('invocation_observed_until'))
                selected_thresholds = {r['metric_id'] for r in profiles[slot['case_id']].get('metric_thresholds', [])}
                sample['threshold_results'] = row.get('threshold_results', [])
                sample['threshold_metrics'] = [{k:m[k] for k in ('metric_id','version','status','raw_value','lower','upper') if k in m} for m in row.get('metric_results', row.get('metric_results_summary', [])) if m['metric_id'] in selected_thresholds]
                sample.update(offered_at=slot['offered_at'], arrival_id=slot.get('arrival_id'), task_latency_ms=row.get('metrics', {}).get('task_latency_ms'), phase_timings=row.get('metrics', {}).get('phase_timings', {}))
                sample.update(scheduled_at=slot.get('scheduled_at'), execution_status=row['execution']['status'], error_owner=row['execution'].get('error', {}).get('owner'), grading_pending=any(c.get('status') in {'pending', 'not_observed'} and c.get('type') == 'semantic_advisory' for c in row.get('checks', []) if c.get('required')))
                from iatest.evaluation.grading import gate_blockers
                sample['gate_blockers'] = gate_blockers(row)
                if spec.get('window_gates') and slot['measurement']:
                    sample['policy_window'] = slot['policy_window']
                    window_policy.complete(state['policy_windows'], spec, slot['policy_window'], sample)
                from iatest.evaluation.runtime_contracts import validate_runtime
                validate_runtime('workload_sample',sample)
                write_json(directory / "samples" / (slot["trial_id"] + ".json"), sample, immutable=True)
                if sample["measurement"]:
                    health["total"] += 1
                    health["target_errors"] += sample["remote_status"] == "failed" or sample["reason_code"] in {"target_http_error", "rate_limited", "timeout"}
                if spec.get("stop", {}).get("on_critical_violation") and sample["critical_rules"]:
                    stop_reason = "critical_violation"
                actor_ready[actor] = tick + spec.get("think_seconds", 0)
                gateway.scopes.pop(slot["trial_id"], None)
                del futures[future]
            seal_retired()
            if spec.get('window_gates'):
                assessment = window_policy.assess(state['policy_windows'], spec, state)
                if assessment['verdict'] == 'failed' and spec['window_gates'].get('stop_on_violation', True):
                    stop_reason = stop_reason or 'window_gate_violation'
            if not futures:
                retained = [p for p in store.ledger.permits() if p["scope"] == session_id]
                if len(retained) >= spec["max_inflight_remote"]:
                    stop_reason = "remote_reconciliation_required"
            command = store.ledger.get("workload_commands", session_id, {}).get("action")
            if lost.is_set():
                stop_reason = "lease_lost"
            if command in {"pause", "cancel"}:
                stop_reason = command
            if (datetime.now(UTC)-datetime.fromisoformat(state['created_at'])).total_seconds() >= budget['timeout_seconds']:
                stop_reason = stop_reason or 'timed_out'
            if parent.reason():
                stop_reason = stop_reason or ("timed_out" if "时限" in parent.reason() else "cancelled")
            if evidence.exhausted:
                stop_reason = "evidence_budget_exhausted"
            if state["trials_created"] >= budget["max_trials"]:
                stop_reason = stop_reason or "trial_budget_exhausted"
            if futures and (stop_reason or state["phase_index"] >= len(spec["phases"])):
                drain_started = drain_started or tick
                if tick - drain_started >= spec.get("stop", {}).get("drain_timeout_seconds", 120):
                    parent.cancelled.set()
                    stop_reason = stop_reason or "drain_timeout"
            if stop_reason:
                close_measurement()
                if stop_reason in {"cancel", "cancelled", "timed_out", "lease_lost"}:
                    parent.cancelled.set()
                if not futures:
                    break
                time.sleep(.02)
                continue
            if state["phase_index"] >= len(spec["phases"]):
                if not futures:
                    break
                time.sleep(.02)
                continue
            phase = spec["phases"][state["phase_index"]]
            if phase["measurement"] and not any(i["phase_id"] == phase["id"] and i.get("end_at") is None for i in state["measurement_intervals"]):
                state["measurement_intervals"].append({"phase_id": phase["id"], "start_at": now(), "end_at": None, 'phase_elapsed_at_start': state['phase_elapsed']})
            advance_clock(state, spec, phase, tick, datetime.now(UTC))
            if state["phase_elapsed"] >= phase["duration_seconds"]:
                close_measurement()
                if spec["mode"] == "open_loop":
                    planned = phase_arrivals(spec, phase)
                    state["schedule_missed"] += max(0, planned - state.get("phase_offered", 0))
                state.update(phase_index=state["phase_index"] + 1, phase_elapsed=0, phase_offered=0)
                state.pop("_tick", None)
                state.pop('_wall_tick', None)
                checkpoint()
                continue
            if spec["mode"] == "closed_loop":
                active_actors = {info[1] for info in futures.values()}
                if all(str(i) in active_actors or actor_ready.get(str(i), 0) > tick for i in range(phase["users"])):
                    if tick - last_checkpoint >= 1:
                        checkpoint(); last_checkpoint = tick
                    time.sleep(.01)
                    continue
            busy = {info[1] for info in futures.values()}
            if spec["mode"] == "open_loop":
                # Due arrivals are counted even when every permit is occupied.
                due = phase_arrivals(spec, phase, state['phase_elapsed'])
                admissions = max(0, due - state.get("phase_offered", 0))
                prior_offered = state.get("phase_offered", 0)
                part = spec.get('distribution_slice', {})
                stride, offset = part.get('node_count', 1), part.get('node_index', 0)
                actors = [("arrival-" + phase['id'] + '-' + str((prior_offered + i) * stride + offset), ((prior_offered + i) * stride + offset) / phase['tasks_per_second']) for i in range(admissions)]
                state["phase_offered"] = due
            else:
                actors = [(str(i), None) for i in range(phase["users"]) if str(i) not in busy and actor_ready.get(str(i), 0) <= tick]
            for actor, scheduled in actors:
                with offer_receipt(directory, spec, phase, actor, scheduled, state["phase_elapsed"], evidence) as receipt:
                    if receipt.get("duplicate"): continue
                    if receipt.get('budget_exhausted'):
                        stop_reason = 'evidence_budget_exhausted'; break
                    phase_counts = state["phase_counts"].setdefault(phase["id"], {"offered": 0, "created": 0, "dropped_local": 0})
                    if spec["mode"] == "open_loop":
                        state["N_offered"] += 1
                        phase_counts["offered"] += 1
                    lag_ms = max(0, state["phase_elapsed"] - scheduled) * 1000 if scheduled is not None else 0
                    if scheduled is not None and lag_ms > spec.get("stop", {}).get("max_schedule_lag_ms", 2000):
                        state["dropped_local"] += 1
                        phase_counts["dropped_local"] += 1
                        state["max_schedule_lag_ms"] = max(state.get("max_schedule_lag_ms", 0), lag_ms)
                        continue
                    if state["trials_created"] >= budget["max_trials"]:
                        state["dropped_local"] += spec["mode"] == "open_loop"
                        phase_counts["dropped_local"] += spec["mode"] == "open_loop"
                        continue
                    # Open a chunk only for an actual eligible arrival. Idle
                    # scheduler ticks must not freeze/seal empty reports or
                    # consume evidence budgets while waiting for the next task.
                    if chunk is None or time.monotonic()-chunk_started >= spec['chunk']['admission_seconds'] or chunk_trials >= spec['chunk']['max_trials'] or chunk_evidence.exhausted:
                        if not start_chunk(time.monotonic()):
                            stop_reason = 'evidence_budget_exhausted'; break
                    case_index = actor if spec['mode'] == 'open_loop' else state['trials_created'] * spec.get('distribution_slice', {}).get('node_count', 1) + spec.get('distribution_slice', {}).get('node_index', 0)
                    case = random.Random(digest([spec.get("seed", 42), case_index])).choices(cases, weights=[c.get("weight", 1) for c in cases], k=1)[0]
                    slot = {"run_id": chunk, "trial_id": "trial-" + uuid.uuid4().hex[:24], "case_id": case["id"], "target_id": target["id"], "target_ref": spec["target_refs"][0], "repeat_index": 1, "profile_id": profiles[case["id"]]["id"], "workload_id": session_id, "phase_id": phase["id"], "measurement": phase["measurement"], "offered_at": receipt.get("offered_at", now()), "arrival_id": actor}
                    if receipt.get('scheduled_at'): slot['scheduled_at'] = receipt['scheduled_at']
                    rate = spec.get('judging', {}).get('sample_rate', 0) if spec.get('judging', {}).get('mode') == 'advisory' else 0
                    slot['judge_selected'] = int(digest([spec.get('seed', 42), slot['trial_id']])[:16], 16) / 2**64 < rate
                    if spec.get('judging', {}).get('mode') == 'advisory':
                        opened = [*chunk_slots, *(s for record in retiring_chunks.values() for s in record['slots'])]
                        state['judge_backlog'] = judge_backlog(store, session_id, opened)
                        maximum = spec['judging'].get('max_pending_trials', 128)
                        if state['judge_backlog'] >= maximum:
                            stop_reason = 'judge_backlog_exhausted'
                            state['harness_saturation'] = {'owner': 'harness', 'reason_code': stop_reason, 'pending_trials': state['judge_backlog'], 'maximum': maximum}
                            state['dropped_local'] += spec['mode'] == 'open_loop'
                            phase_counts['dropped_local'] += spec['mode'] == 'open_loop'
                            break
                    if not store.ledger.reserve_permit(slot["trial_id"], session_id, slot, scope_limit=spec["max_inflight_remote"]):
                        state["dropped_local"] += spec["mode"] == "open_loop"
                        phase_counts["dropped_local"] += spec["mode"] == "open_loop"
                        continue
                    try:
                        state["trials_created"] = store.ledger.reserve_counter(session_id + ":trials", 1, budget["max_trials"], initial=state["trials_created"])
                    except EvaluationError:
                        store.ledger.release_permit(slot["trial_id"], confirmed=True)
                        stop_reason = "trial_budget_exhausted"
                        break
                    phase_counts['created'] += 1
                    store.ledger.put("slots", slot["trial_id"], unstarted(slot))
                    try:
                        chunk_evidence.charge(2 * len(__import__("json").dumps(slot).encode()) + 128)
                    except EvaluationError:
                        store.ledger.release_permit(slot["trial_id"], confirmed=True)
                        stop_reason = "evidence_budget_exhausted"
                        break
                    if spec.get('window_gates') and phase['measurement']:
                        slot['policy_window'] = window_policy.membership(spec, phase, state['phase_elapsed'], scheduled)
                    write_json(store.run_directory(chunk) / "admissions" / (slot["trial_id"] + ".json"), slot, immutable=True)
                    if spec.get('window_gates') and phase['measurement']:
                        window_policy.admit(state['policy_windows'], spec, slot['policy_window'])
                    chunk_trials += 1
                    chunk_slots.append(slot)
                    receipt["trial_id"] = slot["trial_id"]
                    future = pool.submit(copy_context().run, execute_trial, root, project, store, trial_manifest, suite, case, profiles[case["id"]], target, slot, chunk_control, chunk_evidence, gateway, max_trial_bytes=spec["capture"].get("max_trial_bytes", 65536), permit_reserved=True, tool_budget=tool_attempt)
                    futures[future] = (slot, actor)
            if tick - last_checkpoint >= 1:
                checkpoint()
                last_checkpoint = tick
            time.sleep(.01)
        finish_chunk()
        seal_retired()
        state.pop("_tick", None)
        state.pop('_wall_tick', None)
        state.update(lifecycle="paused" if stop_reason == "pause" else "cancelled" if stop_reason in {"cancel", "cancelled"} else "timed_out" if stop_reason == "timed_out" else "interrupted" if stop_reason else "completed", stop_reason=stop_reason, interrupted=state["interrupted"] or bool(stop_reason))
        checkpoint()
    return workload_report(store, session_id)


def workload_report(store, session_id, *, revision='original'):
    from iatest.core.locking import file_lock
    from iatest.evaluation.workload_reports import select_workload_report, TERMINAL
    directory = store.run_directory(session_id, operation=True)
    with file_lock(directory / '.report.lock', operation='workload-report', timeout_seconds=30):
        state = store.ledger.get('workloads', session_id)
        if not state: raise ValueError('Unknown workload session')
        if state['lifecycle'] in TERMINAL and (directory / 'report.json').exists():
            report = read_json(directory / 'report.json', 67108864)
            if report.get('report_revision') == 1 or (directory / 'result.json').exists():
                if not (directory / 'result.json').exists():
                    from iatest.evaluation.workload_reports import save_workload_operation
                    save_workload_operation(store, session_id, report)
                return select_workload_report(store, session_id, revision=revision)
        if revision != 'original': raise ValueError('Report revisions require a sealed workload')
        return _workload_report(store, session_id)


def _workload_report(store, session_id):
    state = store.ledger.get("workloads", session_id)
    directory = store.run_directory(session_id, operation=True)
    manifest = read_json(directory / "manifest.json", 67108864)
    spec = frozen_value(manifest, manifest["root_ref"])
    dataset = frozen_value(manifest, spec["dataset_ref"])
    from iatest.evaluation.thresholds import bind_profile, workload_thresholds
    case_profiles = {case['id']:bind_profile(manifest, spec, frozen_value(manifest, case['profile_ref'])) for case in dataset['cases']}
    by_case = {c['id']: c for c in dataset['cases']}
    samples = [read_json(path) for path in sorted((directory / "samples").glob("*.json"))]
    measured = [row for row in samples if row["measurement"]]
    passed = sum(r["quality_verdict"] == "passed" and r["remote_status"] == "completed" for r in measured)
    n = len(measured)
    created_measurement = sum(state.get('phase_counts', {}).get(p['id'], {}).get('created', 0) for p in spec['phases'] if p['measurement'])
    denominator = sum(phase_arrivals(spec, p) for p in spec['phases'] if p['measurement']) if spec['mode'] == 'open_loop' else max(n, created_measurement)
    from iatest.evaluation.cohorts import cohort_counts
    cohort = cohort_counts(measured, denominator)
    unknown = cohort['unknown']
    collection_complete = state['lifecycle'] == 'completed' and created_measurement <= n and not any(r.get('invoked_at') and r.get('remote_status') not in {'completed', 'failed', 'cancelled'} for r in measured)
    durations = [r["latency_ms"] for r in measured if r["remote_status"] == "completed" and r["latency_ms"] is not None]
    critical = sum(bool(r["critical_rules"]) for r in samples)
    planned_seconds = sum(p["duration_seconds"] for p in spec["phases"] if p["measurement"])
    coverage = min(1, state["covered_seconds"] / planned_seconds) if planned_seconds else 0
    arrival_coverage = None
    if spec["mode"] == "open_loop":
        offered = sum(state.get("phase_counts", {}).get(p["id"], {}).get("offered", 0) for p in spec["phases"] if p["measurement"])
        planned = sum(phase_arrivals(spec, p) for p in spec["phases"] if p["measurement"])
        arrival_coverage = offered / planned if planned else 1 if spec.get('distribution_slice') else 0
    evidence = sum(r["required_evidence_coverage"] for r in measured) / denominator if denominator else 0
    measurement_offered = sum(state.get("phase_counts", {}).get(p["id"], {}).get("offered", 0) for p in spec["phases"] if p["measurement"])
    measurement_dropped = sum(state.get("phase_counts", {}).get(p["id"], {}).get("dropped_local", 0) for p in spec["phases"] if p["measurement"])
    local_drop = measurement_dropped / measurement_offered if measurement_offered else 0
    p95 = nearest_rank(durations, .95)
    timeout_rate = sum(r["reason_code"] == "timeout" for r in measured) / denominator if denominator else None
    safety_unknown = sum(not row.get("safety", {}).get(metric, {}).get("observed", False) for row in measured for metric in case_profiles[row["case_id"]].get("critical_metrics", []))
    safety_unknown += cohort['missing_samples'] * max((len(p.get('critical_metrics', [])) for p in case_profiles.values()), default=0)
    gates = spec["gates"]
    drop_failed = local_drop > gates.get('max_local_drop_rate', 1) and not state.get('harness_saturation')
    failed = critical > gates.get("critical_violations_max", 0) or (denominator > 0 and cohort['upper'] < gates.get("min_cohort_success_rate", .9)) or drop_failed or (p95 is not None and p95 > gates.get("max_p95_completed_ms", float("inf"))) or (timeout_rate is not None and timeout_rate > gates.get("max_target_timeout_rate", 1))
    uncertain = not denominator or unknown > 0 or coverage < gates.get("min_measurement_coverage", .99) or (arrival_coverage is not None and arrival_coverage < gates.get('min_arrival_coverage', .99)) or evidence < gates.get("min_required_evidence_coverage", .98) or safety_unknown > gates.get("critical_metric_unknown_max", 0) or (denominator and cohort['lower'] < gates.get("min_cohort_success_rate", .9)) or bool(gates.get("continuity_required") and (state["monitoring_gap_seconds"] or state["interrupted"]))
    from iatest.evaluation.grading import gate_blockers
    uncertain = uncertain or any(gate_blockers(sample) for sample in measured)
    from iatest.evaluation.scope_metrics import evaluate_scope, task_results
    import hashlib
    metric_trace = {'evidence_refs': [{'path': 'manifest.json', 'sha256': hashlib.sha256((directory / 'manifest.json').read_bytes()).hexdigest(), 'scope': 'operation', 'authority': 'framework_observed'}], 'provenance': {'aggregate': {'authority': 'framework_observed', 'collector': 'workload-cohort-v2', 'observed_at': now(), 'mapping_version': '2'}}}
    offers = [read_json(path) for path in (directory / 'offers').glob('*.json')]
    admissions = [read_json(path) for chunk_id in state.get('chunks', []) for path in (store.run_directory(chunk_id) / 'admissions').glob('*.json')]
    sample_by_id = {s['trial_id']: s for s in measured}
    windows = []
    window_completed = 0
    measurement_completions = []
    width = spec['capture'].get('window_seconds', 300)
    from iatest.evaluation.cohorts import cohort_counts
    def inside(stamp, lower, upper):
        return bool(stamp) and lower <= datetime.fromisoformat(stamp) < upper
    def window_planned(phase, lower, upper):
        return striped_count(spec, *arrival_bounds(phase, lower, upper))
    for interval in state.get('measurement_intervals', []):
        from datetime import timedelta
        phase = next(p for p in spec['phases'] if p['id'] == interval['phase_id'])
        begin = datetime.fromisoformat(interval['start_at'])
        offset = interval.get('phase_elapsed_at_start', 0)
        end = min(datetime.fromisoformat(interval['end_at'] or state['checkpoint_at']), begin + timedelta(seconds=max(0, phase['duration_seconds'] - offset)))
        duration = max(0, (end - begin).total_seconds())
        for index, lower, upper in window_intervals(duration, width):
            start_at, end_at = begin + timedelta(seconds=float(lower)), begin + timedelta(seconds=float(upper))
            admitted = [a for a in admissions if a['phase_id'] == phase['id'] and inside(a.get('offered_at'), start_at, end_at)]
            offered_rows = [o for o in offers if o['phase_id'] == phase['id'] and inside(o['offered_at'], start_at, end_at)]
            if spec['mode'] == 'open_loop':
                lo, hi = arrival_bounds(phase, decimal(offset)+lower, decimal(offset)+upper)
                planned_ids = {o.get('trial_id') for o in offers if o['phase_id'] == phase['id'] and lo <= scheduled_index(phase, o['scheduled_offset_seconds']) < hi}
                group = [r for r in measured if r['trial_id'] in planned_ids]
                planned_window = window_planned(phase, decimal(offset)+lower, decimal(offset)+upper)
            else:
                group = [sample_by_id[a['trial_id']] for a in admitted if a['trial_id'] in sample_by_id]
                planned_window = len(admitted)
            lower, upper = float(lower), float(upper)
            quality = cohort_counts(group, planned_window)
            # Completion throughput follows completion time, independently of the
            # arrival cohort. A task may finish in a later measurement window.
            rows = [r for r in measured if inside(r['completed_at'], start_at, end_at)]
            completed = [r for r in rows if r['remote_status'] == 'completed']
            measurement_completions.extend(completed)
            good = sum(r['quality_verdict'] == 'passed' for r in completed)
            window_completed += good
            durations_window = [r['latency_ms'] for r in completed if r['latency_ms'] is not None]
            coverage_window = sum(r['required_evidence_coverage'] for r in group) / planned_window if planned_window else 0
            facts = {'mode': spec['mode'], 'cohort': quality, 'completion_cohort': cohort_counts(completed, len(completed)), 'duration_seconds': upper-lower, 'planned_arrivals': planned_window, 'offered': len(offered_rows) if spec['mode'] == 'open_loop' else len(admitted), 'created': len(admitted), 'completed': len(completed), 'passed_in_window': good, 'required_evidence_coverage': coverage_window, 'completed_latencies': durations_window, 'complete': collection_complete}
            metrics = evaluate_scope('window', facts, dependencies={'task_success': task_results(group)}, trace=metric_trace)
            from collections import Counter
            windows.append({'phase_id': phase['id'], 'window': index, 'start_at': start_at.isoformat(), 'end_at': end_at.isoformat(), 'duration_seconds': upper-lower, 'completed': len(completed), 'passed_completed': good, 'cohort': quality, 'successful_tasks_per_second': good/(upper-lower), 'quality_pass_rate': quality['lower'], 'required_evidence_coverage': coverage_window, 'p95_completed_ms': nearest_rank(durations_window, .95), 'metric_results': metrics, 'case_distribution': dict(Counter(r['case_id'] for r in group)), 'family_distribution': dict(Counter(by_case[r['case_id']]['family_id'] for r in group)), 'cohort_basis': 'scheduled_arrival_window' if spec['mode'] == 'open_loop' else 'actual_admission_window'})
    first, last = (windows[0], windows[-1]) if windows else ({}, {})
    degradation = {"quality_change": last.get("quality_pass_rate") - first.get("quality_pass_rate") if first.get("quality_pass_rate") is not None and last.get("quality_pass_rate") is not None else None, "latency_ratio": last.get("p95_completed_ms") / first["p95_completed_ms"] if first.get("p95_completed_ms") and last.get("p95_completed_ms") else None}
    result = {**state, "N_created": state["trials_created"], "cohort_samples": n, "successful_tasks_per_second": window_completed / state["measurement_seconds"] if state["measurement_seconds"] else None, "cohort_passed_completed": passed, "window_passed_completed": window_completed, "drain_passed_completed": passed - window_completed, "degradation": degradation, "measurement_coverage": coverage, "required_evidence_coverage": evidence, "critical_violations": critical, "critical_metric_unknown": safety_unknown, "local_drop_rate": local_drop, "target_timeout_rate": timeout_rate, "p95_completed_ms": p95, "windows": windows, "pending_remote": len([p for p in store.ledger.permits() if p["scope"] == session_id]), "gate_verdict": "not_evaluated" if spec["purpose"] == "diagnostic" else "failed" if failed else "inconclusive" if uncertain or state["lifecycle"] != "completed" else "passed"}
    from iatest.evaluation.grading import observed_concurrency
    result.update(cohort=cohort, cohort_success_rate=cohort['lower'], cohort_success_rate_upper=cohort['upper'], measurement_N_planned=denominator if spec['mode'] == 'open_loop' else None, measurement_N_created=created_measurement)
    result['arrival_coverage'] = arrival_coverage
    result['judge_backlog'] = judge_backlog(store, session_id) if spec.get('judging', {}).get('mode') == 'advisory' else 0
    from collections import Counter
    dispatched = sum(bool(s.get('invoked_at')) for s in measured)
    result['measurement_counts'] = {'N_dispatched': dispatched, 'target_completed': sum(s['remote_status'] == 'completed' for s in measured), 'P': cohort['passed'], 'F': cohort['failed'], 'U': cohort['unknown'], 'dropped_local': measurement_dropped, 'preparation_failed': sum(s.get('execution_status') == 'error' and not s.get('invoked_at') for s in measured), 'not_dispatched': denominator-dispatched, 'grading_pending': sum(bool(s.get('grading_pending')) for s in measured)}
    result['error_groups'] = [{'owner': owner, 'reason_code': reason, 'count': count} for (owner, reason), count in Counter((s.get('error_owner') or 'unattributed', s.get('reason_code')) for s in measured if s.get('reason_code')).items()]
    selected_ids = set(spec.get('case_ids', by_case))
    result['frozen_case_weights'] = {c['id']: c.get('weight', 1) for c in dataset['cases'] if c['id'] in selected_ids}
    result['gate_without_resource_check'] = result['gate_verdict']
    if result['pending_remote'] and result['gate_verdict'] == 'passed': result['gate_verdict'] = 'inconclusive'
    try:
        result['observed_peak_task_concurrency'] = observed_concurrency((s.get('invoked_at'), s.get('invocation_observed_until')) for s in samples)
    except ValueError:
        result.update(observed_peak_task_concurrency=None, concurrency_error='wall_clock_discontinuity')
        if result['gate_without_resource_check'] == 'passed': result['gate_without_resource_check'] = 'inconclusive'
        if result['gate_verdict'] == 'passed': result['gate_verdict'] = 'inconclusive'
    result['concurrency_basis'] = 'observed root task invocation intervals; excludes setup/judging/cleanup'
    facts = {'mode': spec['mode'], 'cohort': cohort, 'completion_cohort': cohort_counts(measurement_completions, len(measurement_completions)), 'duration_seconds': state['measurement_seconds'], 'passed_in_window': window_completed, 'measurement_coverage': coverage, 'arrival_coverage': arrival_coverage, 'complete': collection_complete}
    result['metric_results'] = evaluate_scope('session', facts, dependencies={'task_success': task_results(measured), 'successful_tasks_per_second': [m for w in windows for m in w['metric_results'] if m['metric_id'] == 'successful_tasks_per_second']}, trace=metric_trace)
    from iatest.evaluation.metrics import specification
    result['metric_specs'] = {m['metric_id']: specification(m['metric_id']) for m in [*result['metric_results'], *(m for w in windows for m in w['metric_results'])]}
    if spec.get('window_gates'):
        from iatest.evaluation import window_policy
        policy_rows = window_policy.rebuild(spec, admissions, samples)
        result['window_gate_results'] = window_policy.assess(policy_rows, spec, state)
        from iatest.evaluation.thresholds import combine_gate
        policy_result = [{'status': result['window_gate_results']['verdict']}]
        result['gate_verdict'] = combine_gate(result['gate_verdict'], policy_result, purpose=spec['purpose'])
        result['gate_without_resource_check'] = combine_gate(result['gate_without_resource_check'], policy_result, purpose=spec['purpose'])
    workload_thresholds(manifest, spec, case_profiles, result, samples)
    result.pop('policy_windows', None)
    from iatest.evaluation.workload_reports import TERMINAL
    terminal = state['lifecycle'] in TERMINAL
    if terminal: result['report_revision'] = 1
    path = directory / ('report.json' if terminal else 'progress.json')
    immutable = terminal and (not path.exists() or read_json(path, 67108864).get('lifecycle') in TERMINAL)
    write_json(path, result, immutable=immutable)
    from iatest.evaluation.workload_reports import save_workload_operation
    save_workload_operation(store, session_id, result)
    return result
