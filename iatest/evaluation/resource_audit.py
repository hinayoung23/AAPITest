"""Explain unresolved local resource records without signalling or replaying."""
from __future__ import annotations

import socket
import time
import os

from iatest.evaluation.contracts import digest
from iatest.evaluation.storage import now, read_json


def audit_resources(store):
    rows = []
    targets = {}
    for permit in store.ledger.permits():
        trial_id = permit['id']
        handle = store.ledger.fact('process_handles', trial_id) or store.ledger.get('process_handles', trial_id)
        intent = store.ledger.fact('launch_intents', trial_id) or store.ledger.get('launch_intents', trial_id)
        confirmation = store.ledger.fact('cleanup_confirmations', trial_id)
        investigation = store.ledger.fact('resource_investigations', trial_id)
        row = {'trial_id': trial_id, 'scope': permit['scope'], 'permit_state': permit['state'], 'resource_status': 'pending_reconciliation', 'launch_stage': (intent or {}).get('phase', 'legacy_unknown')}
        if investigation:
            row['investigation'] = investigation
        body = permit['body']
        run_id = body.get('run_id')
        if run_id and run_id not in targets:
            path = store.run_directory(run_id) / 'manifest.json'
            targets[run_id] = read_json(path, 67108864).get('assets', {}) if path.exists() else {}
        target = targets.get(run_id, {}).get(body.get('target_ref'), {}).get('value', {})
        if target.get('adapter') in {'http_standard', 'http_mapping'}:
            row.update(reason_code='remote_lookup_required', next_action='Run eval reconcile using the frozen HTTP target and recorded remote request handle')
            rows.append(row)
            continue
        if handle:
            required = ['host', 'pid', 'start_stamp', 'isolation']
            if (handle.get('platform') == 'win32' or os.name == 'nt' and handle.get('host') == socket.gethostname()) and handle.get('isolation') == 'process':
                required += ['windows_job_name','launch_id']
            if handle.get('isolation') == 'container':
                required += ['docker_host', 'container_name']
                if handle.get('launch_id'): required += ['daemon_id']
            row['missing_fields'] = [key for key in required if not handle.get(key)]
            row['identity'] = {key: handle[key] for key in required if key in handle}
            if row['missing_fields']:
                row.update(reason_code='incomplete_process_identity', next_action='Recover original launch evidence; do not substitute the current Docker context or signal a PID without authentication')
            elif handle.get('host') != socket.gethostname():
                row.update(reason_code='different_control_host', next_action='Reconcile on the recorded control host')
            elif confirmation and confirmation.get('handle_sha256') == digest(handle) and confirmation.get('host') == socket.gethostname():
                row.update(reason_code='durable_cleanup_confirmation', next_action='Run eval reconcile to settle the remaining permit without signalling')
            else:
                row.update(reason_code='identity_available', next_action='Run eval reconcile to query the recorded process or pinned container endpoint')
        elif intent and intent.get('host') == socket.gethostname() and intent.get('phase') == 'prepared':
            row.update(reason_code='launch_not_committed', retry_after_seconds=max(0, intent['activation_deadline'] - time.time()), next_action='After the guard deadline, eval reconcile can confirm that this launch never activated a target')
        else:
            row.update(reason_code='missing_process_identity', missing_fields=['process_handles'], next_action='Inspect original run logs and host evidence; missing legacy identity cannot be inferred from a session ID or repaired by replay')
        rows.append(row)
    return {'observed_at': now(), 'pending_resources': len(rows), 'investigated_legacy_records': sum(r.get('investigation', {}).get('conclusion') == 'historical_identity_unrecoverable' for r in rows), 'resources': rows, 'input_replayed': False, 'resources_modified': False}
