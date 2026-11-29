"""Run-scoped, crash-recoverable deletion of evaluation state and evidence."""
from __future__ import annotations

import shutil

from iatest.core.paths import project_dir, project_reports_root
from iatest.evaluation.contracts import digest, loads
from iatest.evaluation.storage import now, read_json


def deletion_plan(ledger, run_id):
    records = {}
    with ledger.connection() as db:
        for row in db.execute('select namespace,key,body from records'):
            records[(row['namespace'], row['key'])] = loads(row['body'])
    for path in (ledger.directory/'facts').glob('*/*.json'):
        fact = read_json(path, 67108864)
        records.setdefault((fact['namespace'], fact['key']), fact['value'])
    def references_run(value):
        if isinstance(value,dict):
            return any((key in {'run_id','baseline_run_id','candidate_run_id'} and child==run_id) or
                (key in {'chunks','run_ids','child_run_ids'} and isinstance(child,list) and run_id in child) or references_run(child)
                for key,child in value.items())
        return isinstance(value,list) and any(references_run(child) for child in value)
    for (namespace,_),value in records.items():
        if namespace in {'comparisons','experiments','experiment_pending','workloads','distributed_workloads','calibrations'} and references_run(value):
            raise ValueError('A retained evaluation dependency protects the run')
    ids = {run_id}
    run = records.get(('runs', run_id), {})
    ids.update(run.get('trial_ids', []))
    manifest = ledger.directory.parents[2]/'reports/agent'/run_id/'manifest.json'
    if manifest.exists(): ids.update(s['trial_id'] for s in read_json(manifest, 67108864).get('slots', []))
    selected = set()
    while True:
        before = len(ids), len(selected)
        for pair, value in records.items():
            namespace, key = pair
            if namespace == 'retention_tombstones': continue
            payload = value.get('payload', {}) if isinstance(value, dict) else {}
            if namespace == '_events': payload = value.get('body', {})
            associated = isinstance(value, dict) and (value.get('run_id') == run_id or payload.get('run_id') == run_id or
                value.get('parent_trial_id') in ids or value.get('trial_id') in ids or value.get('operation_id') in ids)
            if key in ids or key.split(':',1)[0] in ids or associated:
                selected.add(pair)
                if namespace in {'operations', 'slots', 'judge_workers'}:
                    ids.add(key)
                    if value.get('cache_key'): ids.add(value['cache_key'])
        if before == (len(ids), len(selected)): break
    for permit in ledger.permits():
        if permit['id'] in ids or permit['body'].get('run_id') == run_id or permit['body'].get('operation_id') in ids:
            raise ValueError('Pending evaluation resources protect the run')
    for (namespace, key) in selected:
        value = records[(namespace, key)]
        if namespace == 'slots' and value.get('resource_status') not in (None, 'released'):
            if records.get(('reconciliations', key), {}).get('resource_status') != 'released':
                raise ValueError('Unreconciled evaluation slot protects the run')
        if namespace == 'judge_jobs' and value.get('status') in {'queued', 'running'}:
            raise ValueError('Active judging protects the run')
    # Reserve these identities even if their index/fact was already missing.
    selected.add(('runs', run_id))
    for key in ids:
        for namespace in ('slots', 'remote_handles', 'process_handles', 'launch_intents', 'cleanup_confirmations', 'grade_heads', 'reconciliations', '_permits'):
            selected.add((namespace, key))
    pairs = [list(pair) for pair in sorted(selected)]
    operations = sorted(key for namespace, key in selected if namespace == 'operations')
    return {'run_id': run_id, 'state': 'deleting', 'created_at': now(),
            'record_groups': [pairs[i:i+1000] for i in range(0,len(pairs),1000)],
            'operation_groups': [operations[i:i+1000] for i in range(0,len(operations),1000)]}


def finish_deletion(root, project, ledger, engine, plan):
    run_id = plan['run_id']
    if not ledger.retired('runs', run_id):
        # Called under run and judge leases; include any operations that finished
        # since the read-only preview and recheck all resource protections.
        plan = deletion_plan(ledger, run_id)
    base = project_dir(root, project)
    directories = [project_reports_root(root, project)/'agent'/run_id, engine.directory/'evidence'/run_id, ledger.directory/'shops'/run_id]
    operations = [key for group in plan.get('operation_groups',[plan.get('operation_ids',[])]) for key in group]
    directories.extend(project_reports_root(root, project)/'agent-operations'/key for key in operations)
    pairs = [pair for group in plan.get('record_groups',[plan.get('record_keys',[])]) for pair in group]
    paths = [ledger.directory/'facts'/digest(namespace)[:16]/(digest(key)+'.json') for namespace, key in pairs]
    for path in [*directories, *paths]:
        if path.is_symlink() or not path.resolve().is_relative_to(base.resolve()):
            raise ValueError('Evaluation retention path escaped workspace')
    # Durable intent is written before deleting either indexes or files.
    ledger.put('retention_tombstones', run_id, plan)
    with engine.connection() as db:
        db.execute('delete from runs where id=?', (run_id,))
        db.execute("delete from artifacts where kind='run_context' and id=?", ('ctx-'+run_id,))
    for path in directories:
        if path.exists(): shutil.rmtree(path)
    for path in paths:
        path.unlink(missing_ok=True)
    ledger.put('retention_tombstones', run_id, {**plan, 'state': 'deleted', 'completed_at': now()})
    return len(paths)


def resume_deletions(root, project, ledger, engine):
    # Read the durable intent directly: index loss must not lose a deletion.
    plans = [read_json(p, 67108864)['value'] for p in (ledger.directory/'facts'/digest('retention_tombstones')[:16]).glob('*.json')]
    resumed = 0
    for plan in plans:
        if plan['state'] != 'deleted':
            with ledger.lease('run:'+plan['run_id']), ledger.lease('judge-batch:'+plan['run_id']):
                finish_deletion(root, project, ledger, engine, plan)
                resumed += 1
    return resumed
