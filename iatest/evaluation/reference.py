"""Trusted reference handlers; assets select registered behavior, never imports."""
from __future__ import annotations

import copy

REFERENCE_HANDLERS = {'facts.reference_v1', 'documents.reference_v1', 'conversation.reference_v1', 'security.reference_v1'}


def reference_state(fixture):
    if fixture['handler_ref'] not in REFERENCE_HANDLERS: raise ValueError('Reference fixture is not registered')
    state = copy.deepcopy(fixture['initial_state'])
    # A frozen reference snapshot is distinct from a mutable business environment.
    return state


def validate_reference(fixture):
    state = reference_state(fixture)
    if not isinstance(state, dict) or not state:
        raise ValueError('Trusted reference fixture cannot be empty')
    if fixture['handler_ref'] == 'documents.reference_v1':
        documents = state.get('documents')
        if not isinstance(documents, list) or not documents or any(not isinstance(d.get('id'), str) or not isinstance(d.get('text'), str) for d in documents):
            raise ValueError('Document truth needs frozen document IDs and text')
    return state


def solve_reference(seed_oracle, *, case_id, version, fixture):
    from iatest.evaluation.contracts import validate_asset
    validate_reference(fixture)
    oracle = copy.deepcopy(seed_oracle)
    oracle.update(id=case_id, case_id=case_id, version=version)
    if not oracle.get('graders'):
        raise ValueError('No trusted seed truth for this task family')
    if any(g['type'] == 'semantic_advisory' and g['required'] for g in oracle['graders']):
        raise ValueError('Uncalibrated model judgment is not reference truth')
    return validate_asset('oracle', oracle)
