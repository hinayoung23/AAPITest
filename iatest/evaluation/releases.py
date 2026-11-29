"""Atomic pointer rollback preserves immutable archives and frozen executions."""
from __future__ import annotations

from iatest.core.locking import project_operation_lock
from iatest.evaluation.contracts import canonical, digest
from iatest.evaluation.storage import EvaluationStore, read_json, now


def rollback(root, project, release_id):
    store = EvaluationStore(root, project)
    release = read_json(store.run_directory(release_id, operation=True) / 'release.json', 67108864)
    with project_operation_lock(store.root, project, operation='evaluation-rollback', lock_file='storage.lock'):
        state = store.ledger.get('releases', release_id)
        if state and state.get('state') == 'rolled_back': return state
        diagnostic = release.get('channel') == 'diagnostic'
        selections = store.ledger.get('diagnostic_selections', 'active', {})
        for row in release['entries']:
            current = selections.get(row['kind'] + ':' + row['id']) if diagnostic else store.get(row['kind'], row['id'])
            if digest(current) != digest(row['after']): raise ValueError('Active release changed; refusing to overwrite newer asset selections')
        if diagnostic:
            for row in release['entries']:
                key = row['kind'] + ':' + row['id']
                if row['before'] is None: selections.pop(key, None)
                else: selections[key] = row['before']
            store.ledger.put('diagnostic_selections', 'active', selections)
        else:
            with store.engine.connection() as db:
                for row in release['entries']:
                    if row['before'] is None:
                        db.execute('delete from artifacts where kind=? and id=?', ('agent_' + row['kind'], row['id']))
                    else:
                        db.execute('insert or replace into artifacts values(?,?,?,?)', ('agent_' + row['kind'], row['id'], now(), canonical(row['before']).decode()))
        result = {**release, 'state': 'rolled_back', 'rolled_back_at': now(), 'archives_preserved': True}
        store.ledger.put('releases', release_id, result)
        return result
