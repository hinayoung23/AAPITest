"""Run pre-authorized fixed positive/negative controls before breaking publication."""
from __future__ import annotations

import copy
from iatest.evaluation.contracts import digest
from iatest.evaluation.storage import now, write_json, read_json


def validate_breaking_change(store, reference, template, registry, basis, operation_id, *, timeout_seconds):
    from iatest.evaluation.service import run_suite, frozen_value, preflight
    from iatest.execution.control import RunControl
    manifest = store.freeze(reference)
    suite = frozen_value(manifest, reference)
    if not any(row['kind'] == 'metric_template' and row['value']['id'] == template['id'] for row in manifest['assets'].values()):
        raise ValueError('Fixed regression suite must bind the candidate metric template')
    if suite['purpose'] != 'diagnostic' or suite.get('judge', {}).get('mode', 'off') != 'off':
        raise ValueError('Breaking-change regression requires a deterministic diagnostic suite')
    dataset = frozen_value(manifest, suite['dataset_ref'])
    selected = set(suite.get('case_ids', [c['id'] for c in dataset['cases']]))
    cases = [c for c in dataset['cases'] if c['id'] in selected]
    old = next(row['value'] for row in basis['assets'].values() if row['kind'] == 'metric_template' and row['value']['id'] == template['id'])
    old_metrics = {m['metric_id']: {k: v for k, v in m.items() if k != 'implementation_status'} for m in old['metrics']}
    changed_metrics = {m['metric_id'] for m in template['metrics'] if old_metrics.get(m['metric_id']) != {k: v for k, v in m.items() if k != 'implementation_status'}}
    expected = {c['id']: c.get('provenance', {}).get('regression_expected_quality') for c in cases}
    if set(expected.values()) != {'passed', 'failed'}:
        raise ValueError('Fixed regression controls must include explicitly authored passed and failed cases')
    for case in cases:
        oracle = frozen_value(manifest, case['oracle_ref'])
        required = [g for g in oracle['graders'] if g['required']]
        if not required or any(g['type'] == 'semantic_advisory' for g in required):
            raise ValueError('Regression truth requires nonempty deterministic checks')
    # Include every checked dependency in the publication stale-head guard.
    for ref, entry in manifest['assets'].items():
        if ref in basis['assets'] and basis['assets'][ref]['sha256'] != entry['sha256']:
            raise ValueError('Regression and research dependency versions differ')
        basis['assets'][ref] = copy.deepcopy(entry)
    basis['active_dependencies'].update(manifest.get('active_dependencies', {}))
    basis.setdefault('dependency_channels', {}).update(manifest.get('dependency_channels', {}))
    basis['sha256'] = digest({ref: row['sha256'] for ref, row in basis['assets'].items()})
    for row in manifest['assets'].values():
        candidate = template if row['kind'] == 'metric_template' and row['value']['id'] == template['id'] else registry if row['kind'] == 'source_registry' and row['value']['id'] == registry['id'] else None
        if candidate is not None: row.update(value=copy.deepcopy(candidate), version=candidate['version'], sha256=digest(candidate))
    manifest['sha256'] = digest({ref: row['sha256'] for ref, row in manifest['assets'].items()})
    preflight(manifest)
    if timeout_seconds <= 0: raise ValueError('No time remains for fixed regression controls')
    result = run_suite(store.root, store.project, reference, RunControl(timeout_seconds=timeout_seconds, max_requests=1000), frozen=manifest)
    report = read_json(store.run_directory(result.run_id) / 'report.json', 67108864)
    checks = [{'trial_id': r['trial_id'], 'case_id': r['case_id'], 'expected': expected[r['case_id']], 'observed': r['quality_verdict'], 'passed': r['quality_verdict'] == expected[r['case_id']] and r['execution']['remote_status'] == 'completed' and r['resource_status'] == 'released' and all(c['status'] in {'passed', 'failed'} for c in r['checks'] if c['required'])} for r in report['trials']]
    metrics = [m for r in report['trials'] for m in r.get('metric_results', [])]
    metrics += [m for target in report.get('targets', []) for m in target.get('metric_results', [])]
    metric_checks = [{'metric_id': name, 'observed': any(m['metric_id'] == name and m['status'] == 'graded' and m['assessed'] > 0 for m in metrics)} for name in sorted(changed_metrics)]
    passed = result.lifecycle == 'completed' and len(checks) == len(cases) * suite['trials'] * len(suite['target_refs']) and all(c['passed'] for c in checks) and all(c['observed'] for c in metric_checks)
    value = {'suite_ref': reference, 'run_id': result.run_id, 'passed': passed, 'checks': checks, 'metric_checks': metric_checks, 'candidate_template_sha256': digest(template), 'checked_at': now()}
    write_json(store.run_directory(operation_id, operation=True) / 'regression.json', value, immutable=True)
    return value
