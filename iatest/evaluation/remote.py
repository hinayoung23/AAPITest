"""Frozen evaluation assets for explicitly paired execution nodes."""
from __future__ import annotations

import copy

from iatest.application.engine_analysis import digest as transport_digest
from iatest.evaluation.contracts import digest
from iatest.evaluation.service import preflight, runtime_metadata
from iatest.evaluation.storage import EvaluationStore


def bind_plan(root, project, plan):
    from iatest.engines.store import EngineStore
    from iatest.evaluation.snapshots import ACTIVE_MANIFESTS
    spec = plan['spec']
    if spec.get('bundle_id'):
        return EngineStore(root, project).get_artifact('agent_bundle', spec['bundle_id'])
    reference = spec.get('suite_ref') or spec['workload_ref']
    manifest = copy.deepcopy(ACTIVE_MANIFESTS.get().get(reference) or EvaluationStore(root, project).freeze(reference))
    preflight_manifest(manifest)
    manifest.update(runtime_metadata())
    body = {'schema_version': 1, 'manifest': manifest}
    sha = transport_digest(body)
    value = {**body, 'id': 'eval-bundle-' + sha[:24], 'sha256': sha}
    engine = EngineStore(root, project)
    try: previous = engine.get_artifact('agent_bundle', value['id'])
    except ValueError: engine.save_artifact('agent_bundle', value, artifact_id=value['id'], replace=False)
    else:
        if previous != value: raise ValueError('Existing evaluation bundle differs')
    spec.update(bundle_id=value['id'], bundle_sha256=sha, allowed_origins=origins(manifest))
    return value


def origins(manifest):
    from iatest.core.sandbox import origin
    return sorted({origin(row['value']['endpoint']['base_url']) for row in manifest['assets'].values() if row['kind'] == 'target' and row['value'].get('endpoint')})


def verify_bundle(value, *, require_current=True):
    body = {key: value[key] for key in ('schema_version', 'manifest')}
    if value['sha256'] != transport_digest(body) or value['id'] != 'eval-bundle-' + value['sha256'][:24]:
        raise ValueError('Frozen evaluation bundle digest differs')
    manifest = value['manifest']
    for row in manifest['assets'].values():
        if row['sha256'] != digest(row['value']): raise ValueError('Evaluation bundle asset digest differs')
    if manifest['sha256'] != digest({ref: row['sha256'] for ref, row in manifest['assets'].items()}):
        raise ValueError('Evaluation dependency graph digest differs')
    if require_current and manifest.get('implementation_sha256') != runtime_metadata()['implementation_sha256']:
        raise ValueError('Worker evaluation implementation differs from controller')
    if require_current:
        preflight_manifest(manifest)
    else:
        from iatest.evaluation.contracts import validate_asset
        for row in manifest['assets'].values(): validate_asset(row['kind'], row['value'])
    return manifest


def worker_preflight(root, project, plan, allowed_origins):
    from iatest.engines.store import EngineStore
    from iatest.evaluation.connections import resolve
    from iatest.evaluation.stdio import runner_config
    spec = plan['spec']
    value = EngineStore(root, project).get_artifact('agent_bundle', spec['bundle_id'])
    manifest = verify_bundle(value)
    root_asset = manifest['assets'][manifest['root_ref']]
    if root_asset['kind'] == 'workload' and root_asset['value'].get('distribution'):
        raise ValueError('A remote worker cannot recursively distribute an Agent workload')
    if value['sha256'] != spec['bundle_sha256'] or manifest['root_ref'] != (spec.get('suite_ref') or spec['workload_ref']):
        raise ValueError('Remote plan binding differs from transferred assets')
    if not set(origins(manifest)) <= set(allowed_origins):
        raise PermissionError('Evaluation target exceeds worker-local network authorization')
    for row in manifest['assets'].values():
        if row['kind'] != 'target': continue
        target = row['value']
        if target['adapter'] == 'stdio': runner_config(root, target['launch']['runner_ref'])
        else: resolve(root, target['auth']['connection_ref'], target['endpoint']['base_url'])
    return manifest


def preflight_manifest(manifest):
    root = manifest['assets'][manifest['root_ref']]
    if root['kind'] == 'workload':
        from iatest.evaluation.workload import validate_workload, trial_manifest_for_workload
        validate_workload(root['value'])
        return preflight(trial_manifest_for_workload(manifest))
    return preflight(manifest)


def workload_plan_budget(manifest, explicit):
    result = copy.deepcopy(manifest)
    reference = result['root_ref']; spec = result['assets'][reference]['value']
    budget = spec['session_budget']
    for plan_key, session_key in [('timeout_seconds', 'timeout_seconds'), ('max_requests', 'max_http_requests'), ('max_evidence_bytes', 'max_evidence_bytes')]:
        if plan_key in explicit:
            if explicit[plan_key] > budget[session_key]: raise ValueError('Plan budget may only tighten workload session budget')
            budget[session_key] = explicit[plan_key]
    duration = sum(p['duration_seconds'] for p in spec['phases'])
    if duration + spec['trial_budget'].get('timeout_ms', 60000) / 1000 > min(3600, budget['timeout_seconds']):
        raise ValueError('A remote/engine workload must fit a bounded Plan; use persistent single-host sessions for longer tests')
    result['assets'][reference]['sha256'] = digest(spec)
    result['sha256'] = digest({ref: row['sha256'] for ref, row in result['assets'].items()})
    return result


def project_budget(manifest, explicit, control=None):
    """Only tighten Suite.run_budget; record the effective limits in frozen assets."""
    result = copy.deepcopy(manifest)
    reference = result['root_ref']
    suite = result['assets'][reference]['value']
    limits = {'timeout_seconds': 1800, 'max_requests': 10000, 'max_evidence_bytes': 67108864, **suite.get('run_budget', {})}
    for key in limits:
        if key in explicit:
            if explicit[key] > limits[key]: raise ValueError('Plan budget may only tighten Suite.run_budget: ' + key)
            limits[key] = explicit[key]
    if control is not None:
        remaining = control.remaining()
        if remaining is not None: limits['timeout_seconds'] = min(limits['timeout_seconds'], max(.001, remaining))
    # Timing overhead is not a comparison condition; explicit timeout is frozen.
    frozen_limits = {**limits, 'timeout_seconds': explicit.get('timeout_seconds', suite.get('run_budget', {}).get('timeout_seconds', 1800))}
    suite['run_budget'] = frozen_limits
    result['assets'][reference]['sha256'] = digest(suite)
    result['sha256'] = digest({ref: row['sha256'] for ref, row in result['assets'].items()})
    return result


def import_remote_report(root, project, job, result):
    from iatest.core.locking import file_lock
    store = EvaluationStore(root,project)
    with file_lock(store.run_directory(result.run_id)/'.remote-import.lock',operation='remote-evaluation-import',timeout_seconds=30):
        return _import_remote_report(root,project,job,result)


def _import_remote_report(root, project, job, result):
    from iatest.evaluation.storage import now, read_json, write_json
    from iatest.evaluation.runtime_contracts import validate_runtime
    from iatest.evaluation.reporting import render_report
    store = EvaluationStore(root, project)
    transferred = result.outputs.get('evaluation_report')
    if not isinstance(transferred, dict): raise ValueError('Remote evaluation report is missing')
    value = store.engine.get_artifact('agent_bundle', job['plan']['spec']['bundle_id'])
    manifest = project_budget(verify_bundle(value), job['plan'].get('budget', {}))
    if transferred['manifest_sha256'] != manifest['sha256']: raise ValueError('Remote report used different frozen assets/budgets')
    report = transferred['report']
    if report['run_id'] != result.run_id: raise ValueError('Remote report names a different run')
    if report.get('gate_verdict') != result.verdict.value or report.get('lifecycle') != result.lifecycle:
        raise ValueError('Remote report differs from its canonical result')
    suite, cases, profiles = preflight(manifest)
    planned = len(cases) * suite['trials'] * len(suite['target_refs'])
    if len(report['trials']) != planned: raise ValueError('Remote report lost planned trial slots')
    expected = {(case['id'],target,repeat) for case in cases for target in suite['target_refs'] for repeat in range(1,suite['trials']+1)}
    slots, identities = set(), set()
    for row in report['trials']:
        validate_runtime('trial_result', row)
        if row['run_id'] != result.run_id or row['case_id'] not in profiles or row['target_ref'] not in suite['target_refs']:
            raise ValueError('Remote trial identity differs')
        slot = (row['case_id'],row['target_ref'],row['repeat_index'])
        if slot not in expected or slot in slots or row['trial_id'] in identities:
            raise ValueError('Remote report contains duplicate or unexpected frozen slots')
        if (row['profile_id'] != profiles[row['case_id']]['id']
                or row['target_id'] != manifest['assets'][row['target_ref']]['value']['id']):
            raise ValueError('Remote trial target/profile differs from frozen assets')
        previous = store.ledger.get('slots',row['trial_id'])
        if previous and digest(previous) != digest(row):
            raise ValueError('Remote trial identity is already bound to a different result')
        slots.add(slot); identities.add(row['trial_id'])
    if slots != expected: raise ValueError('Remote report lost frozen slots')
    manifest.update(run_id=result.run_id, slots=[{k: r[k] for k in ('run_id', 'trial_id', 'case_id', 'target_id', 'target_ref', 'repeat_index', 'profile_id')} for r in report['trials']], created_at=now(), environment={'execution_node': job['node_id'], 'authority': 'paired_execution_host', 'raw_evidence_location': 'worker_local'})
    directory = store.run_directory(result.run_id)
    if (directory/'manifest.json').exists():
        sealed = read_json(directory/'manifest.json',67108864)
        if any(digest(sealed.get(k)) != digest(manifest.get(k)) for k in ('sha256','run_id','slots','environment','implementation_sha256')):
            raise ValueError('Remote run is already bound to a different manifest')
        manifest = sealed
    write_json(directory / 'manifest.json', manifest, immutable=True)
    write_json(directory / 'summary.json', {k: v for k, v in report.items() if k != 'trials'}, immutable=True)
    for row in report['trials']:
        write_json(directory / 'trials' / row['trial_id'] / 'result.json', row, immutable=True)
        store.ledger.put('slots', row['trial_id'], row)
    render_report(store, result.run_id, report['trials'])
    store.ledger.put('runs', result.run_id, {'run_id': result.run_id, 'verdict': result.verdict.value, 'lifecycle': result.lifecycle, 'execution_node': job['node_id'], 'created_at': manifest['created_at']})


def import_remote_workload(root, project, job, result):
    from iatest.core.locking import file_lock
    store = EvaluationStore(root,project)
    with file_lock(store.run_directory(result.run_id,operation=True)/'.remote-import.lock',operation='remote-workload-import',timeout_seconds=30):
        return _import_remote_workload(root,project,job,result)


def _import_remote_workload(root, project, job, result):
    from iatest.evaluation.storage import read_json, write_json
    from iatest.evaluation.runtime_contracts import validate_runtime
    store = EvaluationStore(root, project)
    value = store.engine.get_artifact('agent_bundle', job['plan']['spec']['bundle_id'])
    manifest = workload_plan_budget(verify_bundle(value), job['plan'].get('budget', {}))
    output = result.outputs.get('workload_report')
    if not output or output['manifest_sha256'] != manifest['sha256'] or output['report']['id'] != result.run_id:
        raise ValueError('Remote workload report binding differs')
    report = output['report']
    if (report.get('gate_verdict') != result.verdict.value or report.get('lifecycle') != result.lifecycle
            or digest(result.metrics.get('workload')) != digest(report)):
        raise ValueError('Remote workload report differs from its canonical result')
    spec = manifest['assets'][manifest['root_ref']]['value']
    cases = manifest['assets'][spec['dataset_ref']]['value']['cases']
    allowed = set(spec.get('case_ids',[c['id'] for c in cases]))
    phases = {p['id']:p for p in spec['phases']}
    identities = set()
    for sample in output['samples']:
        validate_runtime('workload_sample',sample)
        if (sample['trial_id'] in identities or sample['case_id'] not in allowed or sample['phase_id'] not in phases
                or sample['measurement'] != phases[sample['phase_id']]['measurement']):
            raise ValueError('Remote workload sample identity differs from frozen cases/phases')
        identities.add(sample['trial_id'])
    directory = store.run_directory(result.run_id, operation=True)
    for name,document in [('manifest.json',manifest),('checkpoint.json',report),('report.json',report),
                           *((f"samples/{s['trial_id']}.json",s) for s in output['samples'])]:
        path = directory/name
        if path.exists() and digest(read_json(path,67108864)) != digest(document):
            raise ValueError('Remote workload import would overwrite sealed evidence')
    write_json(directory / 'manifest.json', manifest, immutable=True)
    write_json(directory / 'checkpoint.json', report, immutable=True)
    write_json(directory / 'report.json', report, immutable=True)
    from iatest.engines.store import identifier
    for sample in output['samples']:
        write_json(directory / 'samples' / (identifier(sample['trial_id']) + '.json'), sample, immutable=True)
    store.ledger.put('workloads', result.run_id, {**output['report'], 'execution_node': job['node_id']})
