"""Sealed workload reports and explicit, append-only resource reconciliation."""
from __future__ import annotations

import copy

from iatest.core.locking import file_lock
from iatest.evaluation.contracts import digest
from iatest.evaluation.runtime_contracts import validate_runtime
from iatest.evaluation.storage import now, read_json, write_json

TERMINAL = {'completed', 'cancelled', 'timed_out', 'error'}


def save_workload_operation(store, session_id, report):
    if not store.ledger.get('operations', session_id):
        manifest = read_json(store.run_directory(session_id, operation=True) / 'manifest.json', 67108864)
        store.operation('workload_session', {'resource_ref': manifest['root_ref']}, operation_id=session_id)
    cohort = report['cohort']
    quality = 'failed' if cohort['failed'] else 'inconclusive' if not cohort['planned'] or cohort['unknown'] else 'passed'
    terminal = report['lifecycle'] in TERMINAL
    operation = store.save_operation(session_id, {'lifecycle': 'planned' if report['lifecycle'] == 'queued' else report['lifecycle'], 'state': report['lifecycle'], 'quality_verdict': quality, 'gate_verdict': report['gate_verdict'], 'child_run_ids': report.get('chunks', []), 'workload_summary': {'report_ref': 'report.json' if terminal else 'progress.json', 'report_sha256': digest(report), 'cohort': cohort, 'measurement_coverage': report['measurement_coverage'], 'pending_remote': report['pending_remote']}})
    if terminal:
        write_json(store.run_directory(session_id, operation=True) / 'result.json', operation, immutable=True)
    return operation


def select_workload_report(store, session_id, *, revision='original'):
    directory = store.run_directory(session_id, operation=True)
    report = read_json(directory / 'report.json', 67108864)
    operation = read_json(directory / 'result.json', 67108864) if (directory / 'result.json').exists() else store.ledger.get('operations', session_id)
    if operation:
        summary = operation.get('workload_summary', {})
        if operation.get('gate_verdict') != report['gate_verdict'] or summary.get('pending_remote') != report['pending_remote']:
            raise ValueError('Sealed workload report differs from its canonical operation')
        if summary.get('report_sha256') and summary['report_sha256'] != digest(report):
            raise ValueError('Sealed workload report digest differs')
    if revision in {'original', '1'}: return report
    paths = sorted((directory / 'resource-revisions').glob('*.json'), key=lambda p: int(p.stem))
    if revision != 'latest' and (not revision.isdigit() or int(revision) < 1):
        raise ValueError('Report revision must be original, latest or a positive number')
    if len(paths) > 10000: raise ValueError('Workload resource revision limit exceeded')
    wanted = int(paths[-1].stem) if revision == 'latest' and paths else 1 if revision == 'latest' else int(revision)
    if wanted > 10001: raise ValueError('Workload resource revision limit exceeded')
    for number in range(2, wanted+1):
        record = read_json(directory / 'resource-revisions' / (str(number)+'.json'), 67108864)
        validate_runtime('workload_resource_revision', record)
        if record['session_id'] != session_id or record['revision'] != number or record['previous_sha256'] != digest(report):
            raise ValueError('Workload resource revision chain differs')
        revised, operation = record['report'], record['operation']
        sealed = read_json(store.run_directory(operation['id'], operation=True) / 'result.json', 67108864)
        if digest(sealed) != digest(operation) or operation['gate_verdict'] != revised['gate_verdict'] or operation['workload_summary']['report_sha256'] != digest(revised):
            raise ValueError('Workload resource revision differs from its canonical operation')
        report = revised
    return report


def revise_workload_resources(store, session_id, *, actor='operator', reason='Explicit remote resource reconciliation'):
    if not actor.strip() or not reason.strip(): raise ValueError('Resource revision requires actor and reason')
    directory = store.run_directory(session_id, operation=True)
    with file_lock(directory / '.report.lock', operation='workload-report', timeout_seconds=30):
        previous = select_workload_report(store, session_id, revision='latest')
        if previous['lifecycle'] not in TERMINAL: raise ValueError('Resource revisions require a sealed workload')
        pending = sum(p['scope'] == session_id for p in store.ledger.permits())
        if pending == previous['pending_remote']: return previous
        number = previous.get('report_revision', 1)+1
        if number > 10001: raise ValueError('Workload resource revision limit exceeded')
        report = copy.deepcopy(previous)
        # Only a recorded pre-resource gate can be restored. Legacy reports remain
        # inconclusive rather than inferring a missing quality/clock gate basis.
        basis = previous.get('gate_without_resource_check', previous['gate_verdict'])
        gate = 'inconclusive' if pending and basis == 'passed' else basis
        report.update(pending_remote=pending, gate_verdict=gate, report_revision=number)
        payload = {'session_id': session_id, 'revision': number, 'previous_sha256': digest(previous), 'actor': actor, 'reason': reason}
        key = 'resource-' + digest(payload)[:24]
        store.operation('workload_resource_reconciliation', payload, operation_id=key)
        original = read_json(directory / 'result.json', 67108864)
        operation = store.save_operation(key, {'lifecycle': 'completed', 'quality_verdict': original['quality_verdict'], 'gate_verdict': gate, 'child_run_ids': previous.get('chunks', []), 'workload_summary': {'report_ref': 'resource-revisions/'+str(number)+'.json', 'report_sha256': digest(report), 'cohort': report['cohort'], 'pending_remote': pending, 'measurement_coverage': report['measurement_coverage']}})
        record = {'schema_version': 1, 'session_id': session_id, 'revision': number, 'previous_sha256': digest(previous), 'actor': actor, 'reason': reason, 'created_at': operation['created_at'], 'report': report, 'operation': operation}
        validate_runtime('workload_resource_revision', record)
        write_json(directory / 'resource-revisions' / (str(number)+'.json'), record, immutable=True)
        store.ledger.put('workload_resource_revisions', session_id, {'id': session_id, 'revision': number, 'operation_id': key, 'report_sha256': digest(report), 'updated_at': now()})
        return report
