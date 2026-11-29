"""Persistent single-host workload queue sharing existing leases and evidence."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import UTC, datetime
import copy
import math
import threading
import time
import uuid

from iatest.evaluation.storage import EvaluationStore, now, write_json
from iatest.evaluation.service import frozen_value, runtime_metadata


def submit_workload(root, project, reference, *, require_worker=True):
    from iatest.evaluation.workload import validate_workload, phase_arrivals
    store = EvaluationStore(root, project)
    heartbeat = store.ledger.get('workers', 'sessions')
    if require_worker and (not heartbeat or (datetime.now(UTC) - datetime.fromisoformat(heartbeat['last_seen_at'])).total_seconds() > 15):
        raise ValueError('Detached workload requires a live persistent scheduler worker')
    manifest = store.freeze(reference); manifest.update(runtime_metadata())
    from iatest.evaluation.service import bind_local_runtime
    bind_local_runtime(root, manifest)
    spec = frozen_value(manifest, reference); validate_workload(spec)
    key = 'workload-' + uuid.uuid4().hex[:22]
    stamp = now()
    state = {'id': key, 'resource_ref': reference, 'created_at': stamp, 'checkpoint_at': stamp, 'lifecycle': 'queued',
             'phase_index': 0, 'phase_elapsed': 0, 'elapsed_seconds': 0, 'trials_created': 0,
             'N_planned': sum(phase_arrivals(spec, p) for p in spec['phases']) if spec['mode'] == 'open_loop' else None,
             'N_offered': 0, 'dropped_local': 0, 'chunks': [], 'http_requests': 0, 'tool_attempts': 0, 'evidence_bytes': 0,
             'monitoring_gap_seconds': 0, 'measurement_seconds': 0, 'covered_seconds': 0, 'interrupted': False,
             'phase_counts': {}, 'schedule_missed': 0}
    write_json(store.run_directory(key, operation=True) / 'manifest.json', manifest, immutable=True)
    store.ledger.put('workloads', key, state)
    store.ledger.put('session_jobs', key, {'id': key, 'resource_ref': reference, 'status': 'queued', 'submitted_at': stamp})
    return {'session_id': key, 'status': 'queued', 'manifest_sha256': manifest['sha256']}


def request_resume(store, session_id):
    state = store.ledger.get('workloads', session_id)
    if not state or state['lifecycle'] not in {'paused', 'interrupted', 'running'}:
        raise ValueError('Session is not resumable')
    store.ledger.put('session_jobs', session_id, {'id': session_id, 'status': 'queued', 'resume': True, 'submitted_at': now()})


def execute_session(root, project, job):
    from iatest.evaluation.workload import run_workload
    from iatest.evaluation.recovery import reconcile
    store = EvaluationStore(root, project)
    with store.ledger.lease('session-job:' + job['id']):
        store.ledger.put('session_jobs', job['id'], {**job, 'status': 'running', 'started_at': now()})
        try:
            retained = [p for p in store.ledger.permits() if p['scope'] == job['id']]
            for permit in retained:
                result = reconcile(root, project, permit['id'], cancel=True)
                if result['resource_status'] != 'released':
                    raise RuntimeError('Remote reconciliation incomplete; no task replayed')
            result = run_workload(root, project, session_id=job['id'])
            store.ledger.put('session_jobs', job['id'], {**job, 'status': result['lifecycle'], 'finished_at': now()})
            return result
        except Exception as exc:
            store.ledger.put('session_jobs', job['id'], {**job, 'status': 'needs_reconciliation', 'error': str(exc), 'finished_at': now()})
            raise


def worker(root, project, *, stop=None, max_sessions=2, poll_seconds=1):
    stop = stop or threading.Event()
    store = EvaluationStore(root, project)
    with store.ledger.lease('workload-worker'), ThreadPoolExecutor(max_workers=max_sessions, thread_name_prefix='iatest-session') as pool, ThreadPoolExecutor(max_workers=2, thread_name_prefix='iatest-judge') as judges:
        active, judge_active = {}, {}
        # A previous worker may have died after claiming. Recovery never resends recorded POSTs.
        for job in store.ledger.list('session_jobs', 10000):
            if job['status'] == 'running':
                store.ledger.put('session_jobs', job['id'], {**job, 'status': 'queued', 'recovered_from_worker_exit': True})
        for job in store.ledger.list('judge_jobs', 10000):
            if job['status'] == 'running':
                store.ledger.put('judge_jobs', job['id'], {**job, 'status': 'queued', 'recovered_from_worker_exit': True})
        for job in store.ledger.list('distributed_jobs', 10000):
            if job['status'] == 'running':
                store.ledger.put('distributed_jobs', job['id'], {**job, 'status': 'needs_reconciliation', 'error': 'Worker restarted; existing remote jobs must be reconciled, never replayed'})
        while not stop.is_set():
            store.ledger.put('workers', 'sessions', {'id': 'sessions', 'last_seen_at': now(), 'active': list(active), 'active_judges': list(judge_active)})
            for key, future in list(active.items()):
                if future.done():
                    try: future.result()
                    except Exception: pass  # already persisted; worker remains available
                    del active[key]
            for key, future in list(judge_active.items()):
                if future.done():
                    try: future.result()
                    except Exception: pass
                    del judge_active[key]
            for job in reversed(store.ledger.list('session_jobs', 10000)):
                if len(active) >= max_sessions: break
                if job['status'] == 'queued' and job['id'] not in active:
                    active[job['id']] = pool.submit(copy_context().run, execute_session, root, project, job)
            for job in reversed(store.ledger.list('judge_jobs', 10000)):
                key = 'judge:' + job['id']
                if len(judge_active) >= 2: break
                if job['status'] == 'queued' and key not in judge_active:
                    store.ledger.put('judge_jobs', job['id'], {**job, 'status': 'running'})
                    judge_active[key] = judges.submit(copy_context().run, execute_judge, root, project, job)
            from iatest.evaluation.distributed import execute_job as execute_distributed
            for job in reversed(store.ledger.list('distributed_jobs', 10000)):
                key = 'distributed:' + job['id']
                if len(active) >= max_sessions: break
                if job['status'] == 'queued' and key not in active:
                    active[key] = pool.submit(copy_context().run, execute_distributed, root, project, job)
            stop.wait(min(5, max(.1, poll_seconds)))
        for key in active:
            if key.startswith('distributed:'):
                store.ledger.put('distributed_commands', key.removeprefix('distributed:'), {'action': 'cancel', 'requested_at': now(), 'reason': 'worker_shutdown'})
            elif not key.startswith('judge:'):
                store.ledger.put('workload_commands', key, {'action': 'pause', 'requested_at': now(), 'reason': 'worker_shutdown'})


def execute_judge(root, project, job):
    from iatest.evaluation.semantic import judge_run
    store = EvaluationStore(root, project)
    try:
        return judge_run(root, project, job['id'])
    except Exception as exc:
        store.ledger.put('judge_jobs', job['id'], {**job, 'status': 'error', 'error': str(exc), 'finished_at': now()})
        raise
