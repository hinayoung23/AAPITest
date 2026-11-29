"""Preserve durable trial facts when finalization fails; never replay a target."""
from __future__ import annotations

import copy

from iatest.core.redaction import redact
from iatest.evaluation.control import classify_error, EvaluationError
from iatest.evaluation.runtime_contracts import TRIAL_FIELDS, validate_runtime
from iatest.evaluation.storage import now, read_json, write_json


def preserve_observations(store, slot, recorder, row, snapshot, state, target, *, trace_complete=False, state_complete=False):
    """Keep already received usage and raw evidence even if scoring failed."""
    from iatest.evaluation.costs import target_cost
    usage = (snapshot or {}).get('usage')
    row['metrics']['target_tokens'] = {'value':usage['total_tokens'],'source':'target_reported','estimated':bool(usage.get('estimated',False))} if isinstance(usage,dict) and type(usage.get('total_tokens')) is int and usage['total_tokens']>=0 else None
    try: row['metrics']['target_cost'] = target_cost(usage,target.get('pricing'))
    except ValueError as exc:
        row['metrics'].update(target_cost=None,target_cost_error=recorder.safe(str(exc)))
    directory = store.run_directory(slot['run_id'])/'trials'/slot['trial_id']
    refs = row.setdefault('evidence_refs',[])
    if recorder.path.exists() and 'trajectory.jsonl' not in refs: refs.append('trajectory.jsonl')
    for name,value in (('snapshot.json',snapshot),('business-state.json',state)):
        if value is None: continue
        try:
            if not (directory/name).exists():
                safe = recorder.safe(value)
                recorder.charge_document(safe)
                write_json(directory/name,safe,immutable=True)
            if name not in refs: refs.append(name)
        except (OSError,ValueError,EvaluationError):
            row['persistence_error'] = 'observation_persistence_failed'
            row['required_evidence_coverage'] = 0
    try:
        if not (directory/'trace.json').exists():
            import hashlib
            from iatest.evaluation.traces import active_trace
            evidence_refs = [{'path':name,'sha256':hashlib.sha256((directory/name).read_bytes()).hexdigest(),'scope':'trial',
                'authority':'gateway_observed' if name=='trajectory.jsonl' and trace_complete else 'framework_observed' if name=='business-state.json' else 'target_reported'} for name in refs if (directory/name).is_file()]
            trace = active_trace(slot,snapshot,recorder.copy_events(),row['metrics'],trace_complete=trace_complete,evidence_refs=evidence_refs)
            safe = recorder.safe(trace)
            recorder.charge_document(safe)
            write_json(directory/'trace.json',safe,immutable=True)
            row['trace_completeness'] = trace['completeness']
            row['observability'] = 'O2' if trace_complete and state_complete else 'O0'
        if 'trace.json' not in refs: refs.append('trace.json')
    except (OSError,ValueError,EvaluationError):
        row['persistence_error'] = 'observation_persistence_failed'


def sealed_trial_result(directory, slot):
    """Read the revision already selected by a durable slot, never choose latest."""
    revision = slot.get('grade_revision',1)
    if type(revision) is not int or revision < 1: return None
    record = False
    if revision > 1:
        path = directory/'revisions'/(str(revision)+'.json')
        record = path.exists()
        if not record: path = directory/('result-r'+str(revision)+'.json')
    else:
        path = directory/'result.json'
    if path.exists():
        try:
            row = read_json(path, 16777216 if record else 4194304)
            if record:
                validate_runtime('grade_revision',row)
                row = row['grade']
            validate_runtime('trial_result', row)
        except (OSError, ValueError): row = None
        if row:
            if row['run_id'] != slot['run_id'] or row['trial_id'] != slot['trial_id']:
                raise ValueError('Sealed trial identity differs from its slot')
            return row
    return None


def retained_trial(store, slot, current=None):
    directory = store.run_directory(slot['run_id'])/'trials'/slot['trial_id']
    row = sealed_trial_result(directory,current or slot)
    if row: return row,True
    candidates = [current] if current else []
    for lookup in (store.ledger.fact, store.ledger.get):
        try:
            value = lookup('slots', slot['trial_id'])
            if value: candidates.append(value)
        except Exception: pass
    if not candidates:
        from iatest.evaluation.service import unstarted
        candidates = [unstarted(slot)]
    row = {k:copy.deepcopy(v) for k,v in candidates[0].items() if k in TRIAL_FIELDS}
    failed = next((v for v in candidates if v.get('quality_verdict') == 'failed'), None)
    if failed:
        for key in ('quality_verdict','gate_verdict','checks','critical_rules','safety','scores','required_evidence_coverage'):
            if key in failed: row[key] = copy.deepcopy(failed[key])
    return row, False


def retain_trial_failure(store, slot, exc, *, current=None, purpose='release_gate', recorder=None):
    """Recover sealed/local facts and settle only explicitly confirmed resources."""
    row, sealed = retained_trial(store, slot, current)
    originally_sealed = sealed
    safe = recorder.safe if recorder else redact
    fault = (row.get('execution',{}).get('finalization_error') if not sealed else None) or safe(classify_error(exc, phase=row.get('execution', {}).get('phase', 'unknown')))
    if not sealed:
        if fault['owner'] != 'grader': row['persistence_error'] = 'trial_finalization_failed'
        row['gate_blockers'] = sorted(set(row.get('gate_blockers', [])) | {'trial_finalization_failed'})
        row['execution']['finalization_error'] = fault
        if row['quality_verdict'] != 'failed': row['quality_verdict'] = 'inconclusive'
        row['gate_verdict'] = 'not_evaluated' if purpose == 'diagnostic' else 'failed' if row['quality_verdict'] == 'failed' else 'inconclusive'
        if current is None:
            # A progress row may say released before session cleanup has run.
            # Only a post-cleanup checkpoint, or absence of all dispatch facts,
            # can establish release without the current execution frame.
            confirmed = row.get('execution', {}).get('phase') in {'finalizing','completed'} and row.get('resource_status') == 'released'
            try:
                dispatched = any(store.ledger.fact(name,slot['trial_id']) or store.ledger.get(name,slot['trial_id']) for name in ('remote_handles','process_handles','launch_intents'))
                confirmed = confirmed or not dispatched
            except Exception: confirmed = False
            row['resource_status'] = 'released' if confirmed else 'pending_reconciliation'
        row = safe(row)
        if recorder: row = recorder.terminal(row)
        validate_runtime('trial_result', row)
        try:
            write_json(store.run_directory(slot['run_id'])/'trials'/slot['trial_id']/'result.json',row,immutable=True)
            sealed = True
        except (OSError, ValueError):
            # Keep the in-memory result and the durable slot below. A permanent
            # storage error must not substitute an empty, not-dispatched result.
            pass
    index_failed = False
    try: store.ledger.put('slots', slot['trial_id'], row)
    except Exception: index_failed = True
    try:
        store.ledger.release_permit(slot['trial_id'],confirmed=row['resource_status']=='released')
    except Exception:
        index_failed = True
        row = copy.deepcopy(row)
        row['resource_status'] = 'pending_reconciliation'
    try:
        store.ledger.put('finalization_repairs',slot['trial_id'],{'trial_id':slot['trial_id'],'run_id':slot['run_id'],'sealed':sealed,'original_grade_unchanged':originally_sealed,'error':fault,'observed_at':now()})
    except Exception: index_failed = True
    if index_failed:
        # This is a report view of an indexing failure; immutable execution
        # evidence stays unchanged and its known failures remain visible.
        row = copy.deepcopy(row)
        row['persistence_error'] = 'terminal_index_persistence_failed'
        row['gate_blockers'] = sorted(set(row.get('gate_blockers', [])) | {'terminal_index_persistence_failed'})
        if row['gate_verdict'] == 'passed': row['gate_verdict'] = 'inconclusive'
    return row
