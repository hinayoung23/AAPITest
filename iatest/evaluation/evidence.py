"""Authenticated-console evidence reads, limited to an attested trial and filename."""
import hashlib
from pathlib import Path

from iatest.engines.store import identifier
from iatest.evaluation.storage import EvaluationStore, read_json, inside

PUBLIC = {'trajectory.jsonl', 'trace.json', 'snapshot.json'}
RESTRICTED = {'business-state.json', 'result.json'}


def read_trial_evidence(root, project, run_id, trial_id, name, *, restricted=False):
    identifier(run_id); identifier(trial_id)
    if name not in PUBLIC | RESTRICTED: raise ValueError('Evidence filename is not allowed')
    if name in RESTRICTED and not restricted: raise PermissionError('This evidence requires explicit restricted viewing')
    store = EvaluationStore(root, project)
    directory = store.run_directory(run_id)
    manifest = read_json(directory / 'manifest.json', 67108864)
    if not any(s['trial_id'] == trial_id for s in manifest['slots']): raise ValueError('Trial does not belong to the selected run')
    trial = directory / 'trials' / trial_id
    original = trial / name
    path = inside(original, directory)
    for component in (directory, directory/'trials', trial, original):
        if component.is_symlink(): raise ValueError('Symlink evidence is not allowed')
    result = read_json(trial / 'result.json', 4194304)
    if name != 'result.json' and name not in result.get('evidence_refs', []): raise ValueError('Evidence is not registered in the sealed trial')
    if path.stat().st_size > 8 * 1024 * 1024: raise ValueError('Evidence exceeds read budget')
    with path.open('rb') as stream: data = stream.read(8 * 1024 * 1024 + 1)
    if len(data) > 8 * 1024 * 1024: raise ValueError('Evidence grew beyond read budget')
    sha = hashlib.sha256(data).hexdigest()
    if (trial/'trace.json').is_file() and name != 'trace.json':
        trace = read_json(trial/'trace.json', 4194304)
        expected = next((r['sha256'] for r in trace['evidence_refs'] if r['path'] == name and r['scope'] == 'trial'), None)
        if expected and sha != expected: raise ValueError('Evidence digest differs from the frozen trace')
    return data, sha
