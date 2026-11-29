"""Bounded distributed Agent workloads using existing paired node transport."""
from __future__ import annotations

import copy
from dataclasses import asdict
import uuid

from iatest.application.engine_analysis import digest as transport_digest
from iatest.engines.contracts import EngineResult
from iatest.evaluation.contracts import digest
from iatest.evaluation.grading import nearest_rank
from iatest.evaluation.remote import origins, runtime_metadata, verify_bundle
from iatest.evaluation.storage import EvaluationStore, now, write_json
from iatest.evaluation.workload import validate_workload
from iatest.evaluation.schedule import arrival_total


def job_cleanup_confirmed(job):
    """Queued work may still start; only terminal jobs can settle capacity."""
    if not job or job.get('state') not in {'completed', 'cancelled', 'error'}:
        return False
    if not job.get('start'):
        return True
    result = job.get('result') or {}
    pending = result.get('metrics', {}).get('workload', {}).get('pending_remote')
    reported = result.get('outputs',{}).get('workload_report',{}).get('report',{}).get('pending_remote')
    return job['state'] == 'completed' and type(pending) is int and type(reported) is int and pending == reported == 0


def allocate(manifest, plan, *, session_id='allocation-preview'):
    reference = manifest['root_ref']
    spec = manifest['assets'][reference]['value']
    validate_workload(spec)
    nodes = spec['distribution']['nodes']
    count = len(nodes)
    if spec['max_inflight_remote'] < count: raise ValueError('Every node needs a share of the global remote permit cap')
    def share(value, index): return value // count + int(index < value % count)
    budgets = spec['session_budget']
    total_requests = min(budgets['max_http_requests'], plan.budget.get('max_requests', 10000))
    total_evidence = min(budgets['max_evidence_bytes'], plan.budget.get('max_evidence_bytes', 67108864))
    if min(total_requests, total_evidence, budgets['max_trials'], budgets['max_tool_attempts']) < count:
        raise ValueError('Global budgets cannot fund every selected node')
    result = {}
    for index, node in enumerate(nodes):
        child_manifest = copy.deepcopy(manifest)
        child = child_manifest['assets'][reference]['value']
        child.pop('distribution')
        child['distribution_slice'] = {'node_index': index, 'node_count': count, 'parent_manifest_sha256': manifest['sha256'], 'parent_session_id': session_id}
        child['max_inflight_remote'] = share(spec['max_inflight_remote'], index)
        for phase in child['phases']:
            if spec['mode'] == 'closed_loop':
                if phase['users'] < count: raise ValueError('Each closed-loop phase needs at least one user per node')
                phase['users'] = share(phase['users'], index)
        for key, value in budgets.items():
            if key != 'timeout_seconds': child['session_budget'][key] = share(int(value), index)
        child['session_budget']['max_http_requests'] = share(total_requests, index)
        child['session_budget']['max_evidence_bytes'] = share(total_evidence, index)
        if child.get('judging', {}).get('mode') == 'advisory':
            for key in ('max_model_calls', 'max_tokens'):
                child['judging']['budget'][key] = share(spec['judging']['budget'][key], index)
            if child['judging']['budget']['max_model_calls'] == 0 or child['judging']['budget']['max_tokens'] == 0:
                child['judging'] = {'mode': 'off', 'sample_rate': 0}
        child_manifest['assets'][reference]['sha256'] = digest(child)
        child_manifest['sha256'] = digest({ref: row['sha256'] for ref, row in child_manifest['assets'].items()})
        child_manifest.update(runtime_metadata())
        validate_workload(child)
        body = {'schema_version': 1, 'manifest': child_manifest}
        sha = transport_digest(body)
        bundle = {**body, 'id': 'eval-bundle-' + sha[:24], 'sha256': sha}
        child_plan = asdict(plan)
        child_plan['spec'] = {'workload_ref': reference, 'bundle_id': bundle['id'], 'bundle_sha256': sha, 'allowed_origins': origins(child_manifest)}
        child_plan['budget'] = {**plan.budget, 'max_requests': share(total_requests, index), 'max_evidence_bytes': share(total_evidence, index)}
        result[node] = {'plan': child_plan, 'bundle': bundle, 'permits': child['max_inflight_remote']}
    return result


def _aggregate(manifest, jobs, *, error=''):
    spec = manifest['assets'][manifest['root_ref']]['value']
    identities = [job['node_id'] for job in jobs]
    if len(identities) != len(set(identities)) or any(n not in spec['distribution']['nodes'] for n in identities):
        raise ValueError('Distributed reports contain duplicate or unexpected node identities')
    reports, samples = [], []
    nodes = []
    for job in jobs:
        output = (job.get('result') or {}).get('outputs', {}).get('workload_report')
        nodes.append({'node_id': job['node_id'], 'job_id': job['id'], 'state': job['state'], 'error': job.get('error', ''), 'session_id': (output or {}).get('report', {}).get('id')})
        if output:
            reports.append(output['report'])
            samples.extend({**s, 'node_id': job['node_id']} for s in output['samples'])
    identities = [(s['node_id'], s['trial_id']) for s in samples]
    if len(identities) != len(set(identities)): raise ValueError('Distributed samples contain duplicate trial identities')
    complete = len(reports) == len(spec['distribution']['nodes']) and all(j['state'] == 'completed' and (j.get('result') or {}).get('lifecycle') == 'completed' for j in jobs)
    complete &= all(len([s for s in samples if s['node_id'] == node['node_id']]) == report['trials_created'] for node, report in zip([n for n in nodes if n['session_id']], reports))
    measured = [s for s in samples if s['measurement']]
    passed = sum(s['quality_verdict'] == 'passed' and s['remote_status'] == 'completed' for s in measured)
    n = len(measured)
    from iatest.evaluation.cohorts import cohort_counts
    denominator = sum(arrival_total(p) for p in spec['phases'] if p['measurement']) if spec['mode'] == 'open_loop' else sum(r.get('measurement_N_created', r['cohort_samples']) for r in reports)
    cohort = cohort_counts(measured, denominator)
    unknown = cohort['unknown']
    durations = [s['latency_ms'] for s in measured if s['remote_status'] == 'completed' and s['latency_ms'] is not None]
    planned = sum(arrival_total(p) for p in spec['phases']) if spec['mode'] == 'open_loop' else None
    offered = sum(r['N_offered'] for r in reports)
    dropped = sum(r['dropped_local'] for r in reports)
    measurement_offered = sum(r.get('phase_counts', {}).get(p['id'], {}).get('offered', 0) for r in reports for p in spec['phases'] if p['measurement'])
    measurement_dropped = sum(r.get('phase_counts', {}).get(p['id'], {}).get('dropped_local', 0) for r in reports for p in spec['phases'] if p['measurement'])
    arrival_coverage = measurement_offered/denominator if spec['mode']=='open_loop' and denominator else None
    evidence = sum(s['required_evidence_coverage'] for s in measured) / denominator if denominator else 0
    critical = sum(bool(s['critical_rules']) for s in samples)
    safety_unknown = sum(r['critical_metric_unknown'] for r in reports)
    coverage = min((r['measurement_coverage'] for r in reports), default=0) if complete else 0
    duration = max((r['measurement_seconds'] for r in reports), default=0)
    good = sum(r['window_passed_completed'] for r in reports)
    p95 = nearest_rank(durations, .95)
    drop_rate = measurement_dropped / measurement_offered if measurement_offered else 0
    timeout_rate = sum(s['reason_code'] == 'timeout' for s in measured) / denominator if denominator else None
    gates = spec['gates']
    known_denominator = spec['mode'] == 'open_loop' or complete
    quality_failed = known_denominator and denominator > 0 and cohort['upper'] < gates.get('min_cohort_success_rate', .9)
    timeout_failed = known_denominator and timeout_rate is not None and timeout_rate > gates.get('max_target_timeout_rate', 1)
    failed = critical > gates.get('critical_violations_max', 0) or quality_failed or timeout_failed or complete and (drop_rate > gates.get('max_local_drop_rate', 1) or p95 is not None and p95 > gates.get('max_p95_completed_ms', float('inf')))
    uncertain = not complete or not denominator or unknown > 0 or coverage < gates.get('min_measurement_coverage', .99) or arrival_coverage is not None and arrival_coverage < gates.get('min_arrival_coverage', .99) or evidence < gates.get('min_required_evidence_coverage', .98) or safety_unknown > gates.get('critical_metric_unknown_max', 0) or denominator and cohort['lower'] < gates.get('min_cohort_success_rate', .9) or gates.get('continuity_required') and any(r['interrupted'] or r['monitoring_gap_seconds'] for r in reports)
    from iatest.evaluation.grading import gate_blockers
    uncertain = uncertain or any(gate_blockers(sample) for sample in measured)
    pending = sum(r['pending_remote'] for r in reports)
    return {'schema_version': 1, 'nodes': nodes, 'expected_nodes': len(spec['distribution']['nodes']), 'coverage_complete': bool(complete), 'N_planned': planned, 'N_offered': offered, 'dropped_local': dropped, 'N_created': sum(r['trials_created'] for r in reports), 'cohort_samples': n, 'cohort_success_rate': passed / n if n else None, 'cohort_success_rate_upper': (passed + unknown) / n if n else None, 'required_evidence_coverage': evidence, 'critical_violations': critical, 'critical_metric_unknown': safety_unknown, 'measurement_coverage': coverage, 'successful_tasks_per_second': good / duration if complete and duration else None, 'p95_completed_ms': p95, 'completed_samples': len(durations), 'local_drop_rate': drop_rate, 'target_timeout_rate': timeout_rate, 'global_remote_permit_cap': spec['max_inflight_remote'], 'pending_remote': pending, 'requests': sum(r['http_requests'] for r in reports), 'samples': samples, 'measurement_windows': [{'node_id': n['node_id'], 'windows': r['windows']} for n, r in zip([n for n in nodes if n['session_id']], reports)], 'clock_alignment': 'controller_ready_barrier; per-node observed windows; cross-host clock offset not attested', 'gate_verdict': 'not_evaluated' if spec['purpose'] == 'diagnostic' else 'failed' if failed else 'inconclusive' if uncertain or pending else 'passed', 'error': error}


def aggregate(manifest, jobs, *, error=''):
    value = _aggregate(manifest, jobs, error=error)
    spec = manifest['assets'][manifest['root_ref']]['value']
    measured = [s for s in value['samples'] if s['measurement']]
    denominator = sum(arrival_total(p) for p in spec['phases'] if p['measurement']) if spec['mode'] == 'open_loop' else sum((j.get('result') or {}).get('outputs', {}).get('workload_report', {}).get('report', {}).get('measurement_N_created', len([s for s in measured if s['node_id'] == j['node_id']])) for j in jobs)
    from iatest.evaluation.cohorts import cohort_counts
    cohort = cohort_counts(measured, denominator)
    value.update(cohort=cohort, cohort_success_rate=cohort['lower'], cohort_success_rate_upper=cohort['upper'])
    offered = sum((j.get('result') or {}).get('outputs', {}).get('workload_report', {}).get('report', {}).get('phase_counts', {}).get(p['id'], {}).get('offered', 0) for j in jobs for p in spec['phases'] if p['measurement'])
    value['arrival_coverage'] = offered/denominator if spec['mode']=='open_loop' and denominator and value['coverage_complete'] else None
    if not value['coverage_complete']:
        value['observed_cohort_success_rate'] = value['cohort_success_rate']
        value['observed_N_offered'] = value['N_offered']
        value['observed_N_created'] = value['N_created']
        value.update(cohort_success_rate=None, cohort_success_rate_upper=None, local_drop_rate=None, target_timeout_rate=None, pending_remote=None, N_offered=None, N_created=None)
    from iatest.evaluation.scope_metrics import evaluate_scope, task_results
    facts = {'mode': spec['mode'], 'cohort': cohort, 'duration_seconds': max((s['duration_seconds'] for n in value['measurement_windows'] for s in n['windows']), default=0), 'passed_in_window': sum((j.get('result') or {}).get('outputs', {}).get('workload_report', {}).get('report', {}).get('window_passed_completed', 0) for j in jobs), 'measurement_coverage': value['measurement_coverage'], 'complete': value['coverage_complete'], 'denominator_known': value['coverage_complete'] or spec['mode'] == 'open_loop'}
    facts['duration_seconds'] = max(((j.get('result') or {}).get('outputs', {}).get('workload_report', {}).get('report', {}).get('measurement_seconds', 0) for j in jobs), default=0)
    facts['arrival_coverage'] = value['arrival_coverage']
    value['metric_results'] = evaluate_scope('session', facts, dependencies={'task_success': task_results(measured), 'successful_tasks_per_second': [m for node in value['measurement_windows'] for window in node['windows'] for m in window.get('metric_results', []) if m['metric_id'] == 'successful_tasks_per_second']})
    from iatest.evaluation.thresholds import bind_profile, workload_thresholds, combine_gate
    from iatest.evaluation.service import frozen_value
    dataset = frozen_value(manifest, spec['dataset_ref'])
    profiles = {c['id']:bind_profile(manifest, spec, frozen_value(manifest,c['profile_ref'])) for c in dataset['cases']}
    workload_thresholds(manifest, spec, profiles, value, value['samples'])
    if spec.get('window_gates'):
        results = [(j.get('result') or {}).get('outputs', {}).get('workload_report', {}).get('report', {}).get('window_gate_results', {}) for j in jobs]
        value['window_gate_results'] = {'scope':'per_node_arrival_cohort', 'nodes':results, 'verdict':'failed' if any(r.get('verdict')=='failed' for r in results) else 'passed' if value['coverage_complete'] and all(r.get('verdict')=='passed' for r in results) else 'inconclusive'}
        value['gate_verdict'] = combine_gate(value['gate_verdict'], [{'status':value['window_gate_results']['verdict']}], purpose=spec['purpose'])
    return value


def execute_distributed_workload(root, project, plan, context, manifest, *, session_id=None):
    from iatest.nodes.distributed import dispatch
    from iatest.nodes.store import ControllerStore
    from iatest.evaluation.remote import import_remote_workload
    store = EvaluationStore(root, project)
    key = session_id or 'distributed-eval-' + uuid.uuid4().hex[:22]
    allocation = allocate(manifest, plan, session_id=key)
    directory = store.run_directory(key, operation=True)
    if (directory / 'checkpoint.json').exists():
        raise ValueError('Distributed session already has a dispatch record; reconcile instead of replaying')
    write_json(directory / 'manifest.json', manifest, immutable=True)
    reservations = []
    jobs = []
    dispatched = False
    dispatch_returned = False
    try:
        for node, entry in allocation.items():
            verify_bundle(entry['bundle'])
            try: previous = store.engine.get_artifact('agent_bundle', entry['bundle']['id'])
            except ValueError: store.engine.save_artifact('agent_bundle', entry['bundle'], artifact_id=entry['bundle']['id'])
            else:
                if previous != entry['bundle']: raise ValueError('Distributed evaluation bundle differs')
            for index in range(entry['permits']):
                permit = 'distributed-permit-' + digest([key, node, index])[:24]
                if not store.ledger.reserve_permit(permit, key, {'node_id': node, 'reserved_capacity': 1, 'distributed_session_id': key}):
                    raise ValueError('Global remote permit cap cannot allocate every node')
                reservations.append(permit)
        state = {'id': key, 'lifecycle': 'running', 'created_at': now(), 'reservation_ids': reservations, 'nodes': list(allocation), 'bundle_ids': {n: e['bundle']['id'] for n, e in allocation.items()}, 'manifest_sha256': manifest['sha256']}
        store.ledger.put('distributed_workloads', key, state)
        write_json(directory / 'checkpoint.json', state)
        dispatched = True
        cluster_id, jobs, error = dispatch(root, project, {n: e['plan'] for n, e in allocation.items()}, context.control)
        dispatch_returned = True
        state.update(cluster_id=cluster_id, job_ids=[j['id'] for j in jobs])
        for job in jobs:
            if job.get('result') and job['result'].get('outputs', {}).get('workload_report'):
                import_remote_workload(root, project, job, EngineResult(**job['result']))
        report = aggregate(manifest, jobs, error=error)
        report.update(id=key, lifecycle='completed' if report['coverage_complete'] else 'interrupted', created_at=state['created_at'], reservation_ids=reservations)
        if context.control.reason():
            remaining = context.control.remaining()
            report['lifecycle'] = 'timed_out' if remaining is not None and remaining <= 0 else 'cancelled'
        write_json(directory / 'report.json', report, immutable=True)
        store.ledger.put('distributed_workloads', key, {**state, **{k: v for k, v in report.items() if k != 'samples'}})
        return EngineResult(plan.id, 'agent', run_id=key, lifecycle=report['lifecycle'], verdict=report['gate_verdict'], metrics={k: v for k, v in report.items() if k != 'samples'}, error=error, outputs={'distributed_session': {'value': key, 'sensitive': False}})
    finally:
        by_node = {j['node_id']: j for j in jobs}
        for permit in reservations:
            item = next((p for p in store.ledger.permits() if p['id'] == permit), None)
            if item is None: continue
            job = by_node.get(item['body']['node_id'])
            confirmed = not dispatched or dispatch_returned and not jobs or job_cleanup_confirmed(job)
            store.ledger.release_permit(permit, confirmed=confirmed)


def submit(root, project, reference, *, require_worker=True):
    from datetime import datetime, UTC
    from iatest.evaluation.remote import workload_plan_budget
    store = EvaluationStore(root, project)
    heartbeat = store.ledger.get('workers', 'sessions')
    if require_worker and (not heartbeat or (datetime.now(UTC) - datetime.fromisoformat(heartbeat['last_seen_at'])).total_seconds() > 15):
        raise ValueError('Detached distribution requires a live persistent scheduler worker')
    manifest = store.freeze(reference); manifest.update(runtime_metadata())
    spec = manifest['assets'][reference]['value']; validate_workload(spec)
    if not spec.get('distribution'): raise ValueError('Distributed workload needs explicitly selected paired nodes')
    budget = {'timeout_seconds': min(3600, spec['session_budget']['timeout_seconds']), 'max_requests': min(100000, spec['session_budget']['max_http_requests']), 'max_evidence_bytes': min(67108864, spec['session_budget']['max_evidence_bytes'])}
    workload_plan_budget(manifest, budget)
    key = 'distributed-eval-' + uuid.uuid4().hex[:22]
    job = {'id': key, 'status': 'queued', 'submitted_at': now(), 'reference': reference, 'manifest': manifest, 'plan': {'id': key, 'kind': 'agent', 'spec': {'workload_ref': reference, 'session_id': key}, 'budget': budget}}
    store.ledger.put('distributed_jobs', key, job)
    write_json(store.run_directory(key, operation=True) / 'submission.json', job, immutable=True)
    return {'session_id': key, 'status': 'queued'}


def execute_job(root, project, job):
    from iatest.engines.contracts import ExecutionPlan, EngineContext
    from iatest.engines.registry import create_engine_registry
    from iatest.evaluation.snapshots import snapshot_scope
    from iatest.execution.control import RunControl
    store = EvaluationStore(root, project)
    with store.ledger.lease('distributed-job:' + job['id']):
        store.ledger.put('distributed_jobs', job['id'], {**job, 'status': 'running', 'started_at': now()})
        try:
            if job['manifest']['implementation_sha256'] != runtime_metadata()['implementation_sha256']:
                raise ValueError('Evaluation implementation changed after submission')
            control = RunControl(timeout_seconds=job['plan']['budget']['timeout_seconds'], max_requests=job['plan']['budget']['max_requests'], cancellation_check=lambda: store.ledger.get('distributed_commands', job['id'], {}).get('action') == 'cancel')
            with snapshot_scope({job['reference']: job['manifest']}):
                result = create_engine_registry(root, project).execute(ExecutionPlan.from_dict(job['plan']), EngineContext(control))
            store.engine.save_result(result)
            store.ledger.put('distributed_jobs', job['id'], {**job, 'status': result.lifecycle, 'run_id': result.run_id, 'finished_at': now()})
            return result
        except Exception as exc:
            store.ledger.put('distributed_jobs', job['id'], {**job, 'status': 'needs_reconciliation', 'error': str(exc), 'finished_at': now()})
            raise


def reconcile(root, project, session_id, *, cancel=False):
    from iatest.nodes.store import ControllerStore
    store = EvaluationStore(root, project)
    directory = store.run_directory(session_id, operation=True)
    state = store.ledger.get('distributed_workloads', session_id) or __import__('iatest.evaluation.storage', fromlist=['read_json']).read_json(directory / 'checkpoint.json', 67108864)
    controller = ControllerStore(root, project)
    with controller.connection() as db:
        names = [r[0] for r in db.execute('select id from jobs')]
    matches = [controller.job(name) for name in names]
    matches = [j for j in matches if state['bundle_ids'].get(j['node_id']) == j['plan'].get('spec', {}).get('bundle_id')]
    if cancel and matches:
        controller.cancel([j['id'] for j in matches], 'User requested distributed reconciliation/cancellation')
        matches = [controller.job(j['id']) for j in matches]
    by_node = {j['node_id']: j for j in matches}
    released, pending = [], []
    for permit in store.ledger.permits():
        if permit['scope'] != session_id: continue
        job = by_node.get(permit['body']['node_id'])
        known_stopped = job_cleanup_confirmed(job)
        store.ledger.release_permit(permit['id'], confirmed=known_stopped)
        (released if known_stopped else pending).append(permit['id'])
    result = {'session_id': session_id, 'released_capacity': len(released), 'pending_capacity': len(pending), 'jobs': [{'id': j['id'], 'node_id': j['node_id'], 'state': j['state']} for j in matches], 'input_replayed': False, 'reconciled_at': now()}
    store.ledger.put('distributed_reconciliations', session_id, result)
    return result
