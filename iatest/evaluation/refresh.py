"""Durable, leased refresh jobs with independent interval/cron/event triggers."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
import time

from apscheduler.triggers.cron import CronTrigger

from iatest.evaluation.contracts import digest
from iatest.evaluation.storage import EvaluationStore, now


def next_fire(trigger, after):
    if trigger['type'] == 'date':
        fire = datetime.fromisoformat(trigger['run_at']).astimezone(UTC)
        return fire if fire > after else None
    start = datetime.fromisoformat(trigger['start_at']).astimezone(UTC) if trigger.get('start_at') else None
    if start and trigger['type'] == 'interval':
        if after < start: return start
        periods = int((after - start).total_seconds() // trigger['seconds']) + 1
        return start + timedelta(seconds=periods * trigger['seconds'])
    if trigger["type"] == "interval":
        return after + timedelta(seconds=trigger["seconds"])
    if trigger["type"] == "cron":
        cursor = max(after + timedelta(microseconds=1), start) if start else after + timedelta(microseconds=1)
        fire = CronTrigger.from_crontab(trigger["cron"], timezone=trigger["timezone"]).get_next_fire_time(None, cursor)
        if fire is None:
            raise ValueError("Cron trigger has no next occurrence")
        return fire.astimezone(UTC)
    return None


def execute_job(root, project, job, operation_id):
    store = EvaluationStore(root, project)
    prior = store.ledger.get("operations", operation_id)
    if prior and prior.get("lifecycle") == "completed":
        return prior
    if job["kind"] == "source_watch":
        from iatest.evaluation.sources import watch_sources
        return watch_sources(root, project, job["resource_ref"], budget={**job['budget'], **job.get('monitoring', {}), 'respect_backoff': not job.get('_hint_triggered'), 'check_interval_seconds': job['trigger'].get('seconds', 3600)}, operation_id=operation_id)
    if job["kind"] in {"standards_refresh", "template_refresh"}:
        from iatest.evaluation.sources import refresh_template
        return refresh_template(root, project, job["resource_ref"], discover=job["kind"] == "standards_refresh", activate=job.get("activation_policy") in {'validated_auto', 'diagnostic_auto'}, activation_channel='diagnostic' if job.get('activation_policy') == 'diagnostic_auto' else 'release', budget=job["budget"], operation_id=operation_id, breaking_change_policy=job.get('breaking_change_policy', 'preserve_current_release'), regression_suite_ref=job.get('regression_suite_ref'))
    if job["kind"] == "dataset_refresh":
        from iatest.evaluation.generation import generate_dataset
        return generate_dataset(root, project, job["resource_ref"], activate=job.get("activation_policy") in {'validated_auto', 'diagnostic_auto'}, activation_channel='diagnostic' if job.get('activation_policy') == 'diagnostic_auto' else 'release', budget=job["budget"], operation_id=operation_id)
    raise ValueError("Unregistered refresh job")


def tick(root, project, reference, *, stamp=None, executor=execute_job, job_id=None):
    store = EvaluationStore(root, project)
    _, policy = store.resolve(reference)
    stamp = stamp or datetime.now(UTC)
    if job_id is None:
        return [row for job in policy['jobs'] for row in tick(root, project, reference, stamp=stamp, executor=executor, job_id=job['id'])]
    if not any(j['id'] == job_id for j in policy['jobs']): raise ValueError('Unknown refresh job')
    results = []
    events = store.ledger.events()
    family_scopes = {}
    def relevant(job, event):
        family = event['body'].get('family_id')
        if not family: return True
        if job['id'] not in family_scopes:
            frozen = store.freeze(job['resource_ref'])
            family_scopes[job['id']] = {f['id'] for row in frozen['assets'].values() if row['kind'] == 'source_family' for f in row['value']['families']}
        return family in family_scopes[job['id']]
    with store.ledger.lease('refresh-job:' + policy['id'] + ':' + job_id):
        for job in policy["jobs"]:
            if job['id'] != job_id: continue
            key = policy["id"] + ":" + job["id"]
            previous = store.ledger.get("refresh_jobs", key, {})
            requested_sha = digest({'job': job, 'execution': policy['execution']})
            resuming = previous.get('state') == 'analyzing' and bool(previous.get('operation_id'))
            execution = policy['execution']
            if resuming and previous.get('job_snapshot'):
                # Finish the already submitted operation with its original
                # inputs before adopting a changed policy on the next tick.
                job = previous['job_snapshot']
                execution = previous.get('execution_snapshot', execution)
            state = {**previous, "id": key, "job_id": job["id"], "kind": job["kind"], "resource_ref": job["resource_ref"], "policy_ref": reference}
            if not resuming: state['policy_version'] = policy['version']
            if not resuming and previous.get('configuration_sha256') != requested_sha:
                anchor = previous.get('last_scheduled_at', previous.get('schedule_anchor_at', stamp.isoformat()))
                for field in ('next_run_at', 'retry_at', 'one_shot_finished', 'attempt', 'cycle', 'operation_id', 'cycle_event_ids', 'cycle_model_deadline_epoch'):
                    state.pop(field, None)
                state.update(configuration_sha256=requested_sha, policy_version=policy['version'], schedule_anchor_at=anchor)
                trigger = job['trigger']
                scheduled_trigger = job.get('fallback_trigger') if trigger['type'] == 'event' else trigger
                if previous and scheduled_trigger:
                    fire = next_fire(scheduled_trigger, datetime.fromisoformat(anchor))
                    state['next_run_at'] = fire.isoformat() if fire else None
            if not job['enabled'] and not resuming:
                state.update(state='disabled', next_run_at=None, retry_at=None, last_worker_seen_at=stamp.isoformat())
                store.ledger.put('refresh_jobs', key, state)
                continue
            state.update(job_snapshot=job, execution_snapshot=execution)
            if resuming and requested_sha != state.get('configuration_sha256'):
                state['pending_configuration_sha256'] = requested_sha
            else:
                state.pop('pending_configuration_sha256', None)
            scheduled = state.get("next_run_at")
            trigger = job["trigger"]
            fallback = job.get("fallback_trigger")
            selected = []
            if trigger["type"] == "event":
                selected = [e for e in events if e["topic"] in trigger["topics"] and relevant(job, e) and not store.ledger.get("event_deliveries", key + ":" + e["id"])]
                if selected:
                    first = min(datetime.fromisoformat(e["created"]) for e in selected)
                    last = max(datetime.fromisoformat(e["created"]) for e in selected)
                    due_at = min(last + timedelta(seconds=job.get("debounce_seconds", 60)), first + timedelta(seconds=job.get("max_debounce_seconds", 300)))
                else:
                    due_at = None
                if not scheduled and fallback:
                    scheduled = next_fire(fallback, stamp).isoformat()
                event_due = due_at is not None and stamp >= due_at
                due = event_due or bool(scheduled and stamp >= datetime.fromisoformat(scheduled))
                if not event_due:
                    selected = []
            elif trigger['type'] == 'date':
                scheduled = None if state.get('one_shot_finished') else (scheduled or trigger['run_at'])
                due = bool(scheduled and stamp >= datetime.fromisoformat(scheduled))
            else:
                if not scheduled:
                    scheduled = stamp.isoformat() if job.get("bootstrap_on_first_use", False) else next_fire(trigger, stamp).isoformat()
                due = stamp >= datetime.fromisoformat(scheduled)
            retry_at = state.get("retry_at")
            hints = [e for e in events if e['topic'] == 'source_hint' and relevant(job, e) and not store.ledger.get('event_deliveries', key + ':' + e['id'])] if job['kind'] == 'source_watch' and job.get('monitoring', {}).get('prefer_verified_event_channels', True) else []
            if hints:
                selected = hints
                due = True
            if retry_at:
                due = stamp >= datetime.fromisoformat(retry_at)
            if resuming:
                due = True
            if trigger.get('start_at') and stamp < datetime.fromisoformat(trigger['start_at']):
                due = False
                scheduled = next_fire(trigger, stamp).isoformat() if trigger['type'] != 'event' else trigger['start_at']
            state.update(next_run_at=scheduled, overdue=bool(due), last_worker_seen_at=stamp.isoformat())
            if not due:
                store.ledger.put("refresh_jobs", key, state)
                continue
            attempt = state.get('attempt', 1) if resuming else state.get("attempt", 0) + 1
            if (retry_at or resuming) and 'cycle_event_ids' in previous:
                selected = [e for e in events if e['id'] in previous['cycle_event_ids']]
            batch = [e["id"] for e in selected]
            cycle = state.get("cycle") if retry_at or resuming else digest([key, state.get('configuration_sha256'), batch or scheduled])[:24]
            operation_id = previous['operation_id'] if resuming else "refresh-" + cycle + (f'-retry-{attempt}' if attempt > 1 else '')
            state.update(state="analyzing", started_at=now(), attempt=attempt, cycle=cycle,
                         cycle_event_ids=batch, operation_id=operation_id, last_scheduled_at=stamp.isoformat())
            model_budget = dict(job['budget'])
            if job['kind'] != 'source_watch':
                deadline = previous.get('cycle_model_deadline_epoch') if retry_at or resuming else None
                state['cycle_model_deadline_epoch'] = deadline or time.time()+model_budget.get('timeout_seconds',300)
                model_budget.update(_deadline_epoch=state['cycle_model_deadline_epoch'],
                                    _parent_budget={'scope':'refresh-'+cycle,'max_model_calls':model_budget.get('max_model_calls',6),
                                                    'max_tokens':model_budget.get('max_tokens',40000)})
            if selected:
                lag = max(0, (stamp-min(datetime.fromisoformat(e['created']) for e in selected)).total_seconds())
                target = job.get('monitoring', {}).get('event_to_analysis_target_seconds', 300)
                state.update(event_queue_delay_seconds=lag, event_to_analysis_target_seconds=target, analysis_overdue=lag>target)
            store.ledger.put("refresh_jobs", key, state)
            try:
                with store.ledger.lease("refresh-resource:" + job["kind"] + ":" + job["resource_ref"]):
                    result = executor(root, project, {**job, 'budget':model_budget,
                                      '_hint_triggered': any(e['topic'] == 'source_hint' for e in selected)}, operation_id)
                if result.get('lifecycle') == 'error' or result.get('monitoring_gap'):
                    raise ValueError('Refresh operation did not complete a verified check')
                state.update(state=result.get("state", "completed"), last_success_at=now(), last_result=result.get("id"), attempt=0, retry_at=None, error=None, monitoring_gap=False)
                for event in selected:
                    store.ledger.put("event_deliveries", key + ":" + event["id"], {"job_id": key, "event_id": event["id"], "operation_id": operation_id, "processed_at": now()})
                next_trigger = fallback if trigger["type"] == "event" else trigger
                fire = next_fire(next_trigger, stamp) if next_trigger else None
                state['next_run_at'] = fire.isoformat() if fire else None
                if trigger['type'] == 'date': state['one_shot_finished'] = True
            except Exception as exc:
                backoff = execution.get("backoff_seconds", [60, 300])
                retry = (stamp + timedelta(seconds=backoff[min(attempt - 1, len(backoff) - 1)])).isoformat() if attempt < execution.get("max_attempts", 3) else None
                next_trigger = fallback if trigger["type"] == "event" else trigger
                fire = next_fire(next_trigger, stamp) if next_trigger else None
                state.update(state="validation_failed", error=type(exc).__name__, retry_at=retry, monitoring_gap=True, next_run_at=fire.isoformat() if fire else None)
                if retry is None:
                    state["attempt"] = 0
                    if trigger['type'] == 'date': state['one_shot_finished'] = True
            state["finished_at"] = now()
            store.ledger.put("refresh_jobs", key, state)
            results.append(state)
        for event in events:
            consumers = [j for j in policy["jobs"] if j["enabled"] and relevant(j, event) and ((j['kind'] == 'source_watch' and event['topic'] == 'source_hint' and j.get('monitoring', {}).get('prefer_verified_event_channels', True)) or (j["trigger"]["type"] == "event" and event["topic"] in j["trigger"]["topics"]))]
            if consumers and all(store.ledger.get("event_deliveries", policy["id"] + ":" + j["id"] + ":" + event["id"]) for j in consumers):
                store.ledger.acknowledge([event["id"]])
    return results


def worker(root, project, reference, *, stop=None, poll_seconds=5):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import ExitStack
    from contextvars import copy_context
    stop = stop or threading.Event()
    store = EvaluationStore(root, project)
    from iatest.evaluation.session_worker import worker as session_worker
    sessions = threading.Thread(target=session_worker, args=(root, project), kwargs={"stop": stop}, daemon=True)
    def heartbeat():
        while not stop.is_set():
            store.ledger.put('workers', 'refresh', {'id': 'refresh', 'last_seen_at': now(), 'policy_ref': reference})
            stop.wait(5)
    pulse = threading.Thread(target=heartbeat, daemon=True)
    with store.ledger.lease("refresh-worker"), ExitStack() as stack:
        pools = {kind: stack.enter_context(ThreadPoolExecutor(max_workers=1, thread_name_prefix='iatest-' + kind)) for kind in ('source_watch', 'standards_refresh', 'template_refresh', 'dataset_refresh')}
        active = {}
        sessions.start()
        pulse.start()
        try:
            while not stop.is_set():
                store.ledger.put("workers", "refresh", {"id": "refresh", "last_seen_at": now(), "policy_ref": reference})
                for key, future in list(active.items()):
                    if not future.done(): continue
                    try: future.result()
                    except Exception as exc:
                        store.ledger.put('refresh_worker_errors', key, {'id': key, 'error': type(exc).__name__, 'observed_at': now()})
                    del active[key]
                _, policy = store.resolve(reference)
                for job in policy['jobs']:
                    if job['id'] in active: continue
                    previous = store.ledger.get('refresh_jobs', policy['id']+':'+job['id'], {})
                    resuming = previous.get('state') == 'analyzing' and bool(previous.get('operation_id'))
                    changed = bool(previous) and previous.get('configuration_sha256') != digest({'job': job, 'execution': policy['execution']})
                    # Disabling stops new cycles. Already submitted work still
                    # finishes its frozen operation, then adopts the new policy.
                    if not job['enabled'] and not (resuming or changed): continue
                    active[job['id']] = pools[job['kind']].submit(copy_context().run, tick, root, project, reference, executor=execute_job, job_id=job['id'])
                stop.wait(min(30, max(.1, poll_seconds)))
        finally:
            stop.set(); sessions.join(timeout=15); pulse.join(timeout=1)
