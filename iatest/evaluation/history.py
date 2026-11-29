"""Authenticated historical receipts; GenericJSON imports never gain gate authority."""
from __future__ import annotations

import base64
import copy
import hashlib
import hmac
from pathlib import Path
import re

from iatest.core.env import environment_values
from iatest.core.locking import workspace_config_lock
from iatest.evaluation.contracts import canonical, digest, loads, bounded
from iatest.evaluation.service import frozen_value, preflight, runtime_metadata
from iatest.evaluation.storage import EvaluationStore, inside, now, read_json, write_json

FILES = {'trajectory.jsonl', 'trace.json', 'snapshot.json', 'business-state.json'}


def enroll_collector(root, name, key_env, implementation_sha256):
    from iatest.engines.store import identifier
    identifier(name)
    if not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', key_env) or not re.fullmatch(r'[a-f0-9]{64}', implementation_sha256):
        raise ValueError('Collector requires an existing environment reference and pinned implementation digest')
    path = inside(Path(root) / '.iatest/eval-history-collectors.json', Path(root))
    row = {'id': name, 'key_env': key_env, 'implementation_sha256': implementation_sha256}
    with workspace_config_lock(root):
        value = read_json(path) if path.exists() else {'schema_version': 1, 'collectors': {}}
        if name in value['collectors'] and value['collectors'][name] != row:
            raise ValueError('Collector identity is already bound differently; use a new ID')
        value['collectors'][name] = row
        write_json(path, value)
    return row


def signing_key(root, name):
    path = inside(Path(root) / '.iatest/eval-history-collectors.json', Path(root))
    value = read_json(path) if path.exists() else {'collectors': {}}
    row = value['collectors'].get(name)
    if not row: raise PermissionError('Historical collector is not enrolled on this controller')
    secret = environment_values(root).get(row['key_env'])
    if not secret: raise ValueError('Collector signing credential reference is unavailable')
    return row, secret.encode()


def export_receipt(root, project, run_id, trial_id, collector):
    store = EvaluationStore(root, project)
    enrollment, key = signing_key(store.root, collector)
    directory = store.run_directory(run_id)
    manifest = read_json(directory / 'manifest.json', 67108864)
    if manifest['implementation_sha256'] != enrollment['implementation_sha256']:
        raise ValueError('Execution collector differs from enrolled historical authority')
    report = read_json(directory / 'report.json', 67108864)
    trial = next(r for r in report['trials'] if r['trial_id'] == trial_id)
    if trial.get('execution', {}).get('status') != 'completed': raise ValueError('Receipt requires a completed observed execution')
    files, total = {}, 0
    for name in sorted(FILES):
        path = directory / 'trials' / trial_id / name
        if path.exists():
            raw = path.read_bytes(); total += len(raw)
            if total > 4194304: raise ValueError('Historical receipt evidence exceeds 4 MiB')
            files[name] = {'sha256': hashlib.sha256(raw).hexdigest(), 'data': base64.b64encode(raw).decode()}
    payload = {'schema_version': 1, 'collector_id': collector, 'issued_at': now(), 'manifest': manifest, 'trial_result': trial, 'evidence_files': files}
    return {**payload, 'signature': hmac.new(key, canonical(payload), hashlib.sha256).hexdigest()}


def verify_receipt(root, receipt):
    if not isinstance(receipt, dict) or not isinstance(receipt.get('evidence_files'), dict) or len(canonical(receipt)) > 16777216:
        raise ValueError('Historical receipt type/quota is invalid')
    bounded({**receipt, 'evidence_files': {name: {'sha256': value.get('sha256')} for name, value in receipt['evidence_files'].items() if isinstance(value, dict)}})
    if set(receipt) != {'schema_version', 'collector_id', 'issued_at', 'manifest', 'trial_result', 'evidence_files', 'signature'} or receipt['schema_version'] != 1:
        raise ValueError('Invalid historical receipt contract')
    enrollment, key = signing_key(root, receipt['collector_id'])
    payload = {k: v for k, v in receipt.items() if k != 'signature'}
    signature = hmac.new(key, canonical(payload), hashlib.sha256).hexdigest()
    if not isinstance(receipt['signature'], str) or not hmac.compare_digest(receipt['signature'], signature):
        raise PermissionError('Historical receipt signature is invalid')
    manifest = receipt['manifest']
    if manifest.get('implementation_sha256') != enrollment['implementation_sha256']:
        raise PermissionError('Historical implementation is not authorized by this collector binding')
    if set(receipt['evidence_files']) - FILES: raise ValueError('Receipt contains undeclared file paths')
    files, total = {}, 0
    for name, value in receipt['evidence_files'].items():
        if set(value) != {'sha256', 'data'}: raise ValueError('Invalid historical evidence fields')
        raw = base64.b64decode(value['data'], validate=True); total += len(raw)
        if total > 4194304 or hashlib.sha256(raw).hexdigest() != value['sha256']:
            raise ValueError('Historical evidence digest/quota differs')
        files[name] = raw
    from iatest.evaluation.runtime_contracts import validate_runtime
    validate_runtime('run_manifest', manifest)
    validate_runtime('trial_result', receipt['trial_result'])
    if manifest['sha256'] != digest({ref: row['sha256'] for ref, row in manifest['assets'].items()}):
        raise ValueError('Historical dependency manifest digest differs')
    for ref in manifest['assets']: frozen_value(manifest, ref)
    if not {'snapshot.json', 'trace.json'} <= files.keys(): raise ValueError('Historical output evidence is incomplete')
    snapshot = loads(files['snapshot.json'])
    validate_runtime('run_snapshot', snapshot)
    row = receipt['trial_result']
    if snapshot['trial_id'] != row['trial_id'] or snapshot['session_id'] != loads(files['trace.json'])['session_id'] or row['run_id'] != manifest['run_id']:
        raise ValueError('Historical evidence crosses execution identities')
    return files


def evaluate_receipt(root, project, receipt, *, purpose='diagnostic', profile_ref=None):
    store = EvaluationStore(root, project)
    files = verify_receipt(store.root, receipt)
    if purpose not in {'diagnostic', 'release_gate'}: raise ValueError('Unknown historical evaluation purpose')
    source = receipt['trial_result']
    manifest = copy.deepcopy(receipt['manifest'])
    source_suite = frozen_value(manifest, manifest['root_ref'])
    data = frozen_value(manifest, source_suite['dataset_ref'])
    case = next(c for c in data['cases'] if c['id'] == source['case_id'])
    if profile_ref:
        overrides = store.freeze(profile_ref, channel='release' if purpose == 'release_gate' else 'diagnostic')
        if overrides['assets'][profile_ref]['kind'] != 'profile':
            raise ValueError('Historical scoring requires a profile reference')
        for reference, entry in overrides['assets'].items():
            original = manifest['assets'].get(reference)
            if original and original['sha256'] != entry['sha256'] and entry['kind'] not in {'profile','metric_template','source_registry','source_family'}:
                raise ValueError('Historical profile cannot replace frozen execution evidence')
            manifest['assets'][reference] = copy.deepcopy(entry)
        manifest.setdefault('active_dependencies', {}).update(overrides['active_dependencies'])
        manifest.setdefault('dependency_channels', {}).update(overrides.get('dependency_channels', {}))
        case['profile_ref'] = profile_ref
        manifest['assets'][source_suite['dataset_ref']]['value'] = data
        manifest['assets'][source_suite['dataset_ref']]['sha256'] = digest(data)
    profile = frozen_value(manifest, case['profile_ref'])
    implementation = runtime_metadata()
    # A changed dependency policy/evaluator creates a new historical evaluation,
    # never reuses a report computed with an earlier threshold implementation.
    key = 'history-' + digest([receipt, purpose, profile, {r:v['sha256'] for r,v in manifest['assets'].items()}, implementation, 'historical-grading-v2'])[:24]
    directory = store.run_directory(key)
    from iatest.core.locking import file_lock
    with file_lock(directory / '.history.lock', operation='historical-evaluation', timeout_seconds=30):
        if (directory / 'report.json').exists(): return read_json(directory / 'report.json', 67108864)
        return _grade_receipt(store, receipt, files, manifest, source_suite, case, profile, key, purpose, implementation)


def _grade_receipt(store, receipt, files, manifest, source_suite, case, profile, key, purpose, implementation):
    from iatest.evaluation.grading import grade, summarize
    from iatest.evaluation.reporting import render_report
    from iatest.evaluation.thresholds import bind_profile, trial_thresholds, summary_thresholds
    from iatest.evaluation.metrics import evaluate_metrics, aggregate_metrics, specification, dependency_order
    source = receipt['trial_result']
    directory = store.run_directory(key)
    if purpose == 'release_gate' and 'verified_history' not in profile['evaluation_modes']:
        raise ValueError('Historical gates require an explicit verified_history profile')
    suite = {**source_suite, 'id': key, 'version': '1', 'purpose': purpose, 'evaluation_mode': 'verified_history' if purpose == 'release_gate' else 'passive', 'case_ids': [case['id']], 'target_refs': [source['target_ref']], 'trials': 1}
    reference = 'assets/agent/suites/' + key + '.json'
    manifest['assets'][reference] = {'kind': 'suite', 'sha256': digest(suite), 'version': '1', 'value': suite}
    manifest.update(root_ref=reference, run_id=key, created_at=now(), verified_history={'collector_id': receipt['collector_id'], 'receipt_sha256': digest(receipt), 'source_run_id': source['run_id'], 'source_trial_id': source['trial_id'], 'source_implementation_sha256': receipt['manifest']['implementation_sha256']}, sha256=digest({ref: row['sha256'] for ref, row in manifest['assets'].items()}), **implementation)
    selected = {m['id'] for entry in manifest['assets'].values() if entry['kind'] == 'profile' for m in entry['value'].get('selected_metrics', [])}
    manifest['metric_specs'] = [specification(name) for name in dependency_order(sorted(selected), scope='session')]
    manifest['metric_specs_sha256'] = digest(manifest['metric_specs'])
    if purpose == 'release_gate':
        _, _, profiles = preflight(manifest)
        profile = profiles[case['id']]
    else:
        profile = bind_profile(manifest, suite, profile)
    oracle = frozen_value(manifest, case['oracle_ref']) if case.get('oracle_ref') else None
    events = [loads(line) for line in files.get('trajectory.jsonl', b'').splitlines() if line]
    closed = any(e.get('type') == 'tool_trace.closed' and e.get('authority') == 'gateway_observed' for e in events) and not any(e.get('type') == 'late_event' for e in events)
    snapshot = loads(files['snapshot.json'])
    state = loads(files['business-state.json']) if 'business-state.json' in files else None
    trial_id = 'history-trial-' + digest([key, source['trial_id']])[:24]
    row = {**copy.deepcopy(source), 'run_id': key, 'trial_id': trial_id, 'profile_id': profile['id'], 'repeat_index': 1, 'grade_revision': 1, 'purpose': purpose, **grade(oracle, profile, snapshot, state, events, trace_complete=closed, state_complete=state is not None, purpose=purpose), 'historical_source': manifest['verified_history']}
    from iatest.evaluation.traces import normalize
    source_trace = loads(files['trace.json'])
    trace = normalize({'events': events, 'output': snapshot['output'], 'usage': snapshot.get('usage') or {}, 'session_id': snapshot['session_id'], 'timing': source_trace['timing'], 'completeness': source_trace['completeness']}, run_id=key, trial_id=trial_id, collector='authenticated-historical-receipt', trusted_events=True, evidence_refs=source_trace.get('evidence_refs', []))
    for field in ('threshold_results', 'metric_results', 'metric_results_summary', 'semantic_gate_basis'):
        row.pop(field, None)
    row['metric_results'] = evaluate_metrics(profile, oracle, trace, {'state': state or {}}, row)
    trial_thresholds(row, profile, purpose=purpose)
    manifest['slots'] = [{k: row[k] for k in ('run_id', 'trial_id', 'case_id', 'target_id', 'target_ref', 'repeat_index', 'profile_id')}]
    target_summary = {'target_id': row['target_id'], 'profile_id': profile['id'], **summarize([row], [case], 1, suite.get('gates', {}), purpose=purpose, critical_metrics=profile.get('critical_metrics', []))}
    target_summary['metric_results'] = aggregate_metrics([row], [case], 1, profile, target_summary)
    summary_thresholds(target_summary, profile, [row], purpose=purpose)
    summary = {'run_id': key, 'lifecycle': 'completed', 'targets': [target_summary], 'gate_verdict': target_summary['gate_verdict'], 'evaluation_mode': suite['evaluation_mode'], 'external_requests': 0}
    from iatest.evaluation.runtime_contracts import validate_runtime
    validate_runtime('run_manifest', manifest)
    validate_runtime('trial_result', row)
    write_json(directory / 'manifest.json', manifest, immutable=True)
    write_json(directory / 'receipt.json', receipt, immutable=True)
    write_json(directory / 'trials' / row['trial_id'] / 'result.json', row, immutable=True)
    for name, raw in files.items():
        if name == 'trace.json':
            write_json(directory / 'trials' / trial_id / 'source-trace.json', loads(raw), immutable=True)
        else:
            from iatest.core.files import atomic_write_text
            atomic_write_text(directory / 'trials' / trial_id / name, raw.decode(), private=True)
    write_json(directory / 'trials' / trial_id / 'trace.json', trace, immutable=True)
    write_json(directory / 'summary.json', summary, immutable=True)
    store.ledger.put('runs', key, {'run_id': key, 'verdict': summary['gate_verdict'], 'lifecycle': 'completed', 'evaluation_mode': suite['evaluation_mode'], 'created_at': now()})
    return render_report(store, key, [row])
