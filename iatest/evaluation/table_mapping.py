"""Explicit table columns and grouped conversations; no executable mappings."""
from __future__ import annotations

import copy

from iatest.evaluation.contracts import GROUPS, digest, loads, validate_asset

PUBLIC_COLUMNS = {'case_id', 'title', 'input_text', 'input', 'context', 'profile_ref', 'oracle_ref', 'family_id',
                  'fixture_ref', 'fixture_scenario', 'user_driver_ref', 'tool_catalog_ref', 'partition', 'requires', 'tags', 'weight', 'case_json'}
TABLE_COLUMNS = PUBLIC_COLUMNS | {'expected_text', 'expected_tool_calls', 'session_id', 'turn_id'}


def grouped_rows(rows, mapping=None):
    mapping = mapping or {}
    if not isinstance(mapping, dict) or set(mapping) - {'columns', 'ignore_columns'}:
        raise ValueError('Table mapping supports columns and ignore_columns')
    columns, ignored = mapping.get('columns', {}), mapping.get('ignore_columns', [])
    if not isinstance(columns, dict) or any(not isinstance(k, str) or not isinstance(v,str) or v not in TABLE_COLUMNS for k, v in columns.items()):
        raise ValueError('Table columns map source column names to supported Case/Oracle fields')
    if len(set(columns.values())) != len(columns): raise ValueError('Conflicting table column aliases')
    if not isinstance(ignored, list) or any(not isinstance(k, str) for k in ignored) or set(ignored) & set(columns):
        raise ValueError('Invalid ignored table columns')
    groups, errors = {}, []
    for number, raw in enumerate(rows, 2):
        try:
            if not isinstance(raw, dict) or None in raw: raise ValueError('Malformed table row')
            if set(columns) - set(raw): raise ValueError('Mapped source column is missing')
            row = {}
            for key, value in raw.items():
                if key in ignored: continue
                destination = columns.get(key, key)
                if destination not in TABLE_COLUMNS: raise ValueError('Unknown Agent table column: ' + str(key))
                if destination in row: raise ValueError('Conflicting table column aliases')
                row[destination] = value
            session, turn = row.get('session_id'), row.get('turn_id')
            if 'session_id' in row or 'turn_id' in row:
                if not session or not str(turn or '').isdigit() or not 1 <= int(turn) <= 33:
                    raise ValueError('Conversation rows require session_id and turn_id from 1 to 33')
                group = 'session:' + str(session)
                row['turn_id'] = int(turn)
            else:
                group = 'row:' + str(number)
            groups.setdefault(group, []).append((number, row))
        except (ValueError, TypeError) as exc:
            errors.append({'row': number, 'error': str(exc)})
    result = []
    for group, members in groups.items():
        try:
            if group.startswith('session:'):
                members.sort(key=lambda pair: pair[1]['turn_id'])
                if [row['turn_id'] for _, row in members] != list(range(1, len(members)+1)):
                    raise ValueError('Conversation has duplicate or missing turn_id')
                first = members[0][1]
                if any(row.get('input') or row.get('case_json') or row.get('user_driver_ref') for _, row in members):
                    raise ValueError('Grouped rows use input_text and an automatically frozen user driver')
                fixed = TABLE_COLUMNS - {'input_text', 'expected_text', 'expected_tool_calls', 'turn_id'}
                if any(any(row.get(k) != first.get(k) for k in fixed) for _, row in members):
                    raise ValueError('Conversation rows conflict in case identity or shared configuration')
                if not first.get('case_id'):
                    first['case_id'] = 'case-' + digest(group)[:24]
            result.append(members)
        except (ValueError, TypeError) as exc:
            errors.append({'row': members[0][0], 'error': str(exc)})
    return result, errors


def derived_assets(store, case, members, dataset_id, version):
    """Generate private, versioned oracles separately from public Case input."""
    rows = [row for _, row in members]
    key = 'table-' + digest([dataset_id, version, case['id']])[:24]
    entries = []
    def ref(kind): return 'assets/agent/' + GROUPS[kind] + '/' + key + '.json'
    def asset(**value): return {'schema_version': 1, 'id': key, 'version': version, **value}
    if len(rows) > 1:
        if case.get('user_driver_ref'): raise ValueError('Grouped import cannot replace an existing user driver')
        steps = [{'id': 'step-' + str(i+2), 'when': {'input_request_kind': 'next_turn'},
                  'message': {'id': 'u' + str(i+2), 'role': 'user', 'content': row.get('input_text', '')}} for i, row in enumerate(rows[1:])]
        entries.append(('user_driver', asset(kind='scripted', max_turns=len(steps), steps=steps, unmatched_input='stop_with_driver_error')))
        case['user_driver_ref'] = ref('user_driver')
        case['requires'] = sorted(set(case.get('requires', [])) | {'multi_turn'})
    expected = [(i, row['expected_text']) for i, row in enumerate(rows) if row.get('expected_text') not in (None, '')]
    tool_rules, reference_tools = {}, []
    for row in rows:
        raw = row.get('expected_tool_calls')
        if raw in (None, ''): continue
        raw = loads(raw) if isinstance(raw, str) else raw
        if isinstance(raw, list): raw = {'require_tools': raw}
        if not isinstance(raw, dict) or set(raw) - {'require_tools', 'forbidden_attempts', 'reference_tools'}:
            raise ValueError('expected_tool_calls needs require_tools/forbidden_attempts/reference_tools or a list of tool names')
        for name, values in raw.items():
            if not isinstance(values, list) or len(values) > 100 or any(not isinstance(v, str) or not v for v in values):
                raise ValueError('Expected tool names must be a bounded list')
            if name == 'reference_tools': reference_tools.extend(values)
            else: tool_rules.setdefault(name, []).extend(values)
    if not expected and not tool_rules and not reference_tools:
        return [(kind, validate_asset(kind, value)) for kind, value in entries]
    if tool_rules or reference_tools:
        if not case.get('fixture_ref') or not case.get('tool_catalog_ref'):
            raise ValueError('Tool expectations require a controlled fixture and tool catalog')
    profile = copy.deepcopy(store.resolve(case['profile_ref'])[1]) if case.get('profile_ref') else asset(
        evaluation_modes=['active', 'passive', 'replay'], purposes=['diagnostic', 'release_gate'],
        requires={'target_capabilities': [], 'framework_capabilities': []}, required_graders=[],
        dimension_weights={'answer': 1}, selected_metrics=[{'id': 'success_rate', 'version': '1.0'}], critical_metrics=[])
    oracle = copy.deepcopy(store.resolve(case['oracle_ref'])[1]) if case.get('oracle_ref') else asset(case_id=case['id'], graders=[])
    profile.update(id=key, version=version)
    oracle.update(id=key, version=version, case_id=case['id'])
    dimension = next(iter(profile['dimension_weights']))
    def add(grader):
        grader.update(dimension=dimension, required=True, hard=True, weight=1)
        if grader['id'] in {g['id'] for g in oracle['graders']}: raise ValueError('Imported grader identity conflicts with base oracle')
        oracle['graders'].append(grader)
        profile['required_graders'].append({'id': grader['id'], 'dimension': dimension})
    if expected:
        if any(not isinstance(value, str) for _, value in expected): raise ValueError('Expected answers must be text')
        assertion = lambda value: {'id': 'expected-text', 'path': '/text', 'op': 'eq', 'expected': value, 'weight': 1}
        if len(rows) == 1:
            add({'id': 'imported-answer', 'type': 'answer_assertion', 'assertions': [assertion(expected[0][1])]})
        else:
            add({'id': 'imported-answer', 'type': 'conversation_constraints', 'ordered': True,
                 'required_message_ids': ['u'+str(i+1) for i in range(len(rows))],
                 'response_assertions': [{'message_id': 'u'+str(i+1), 'assertions': [assertion(value)]} for i, value in expected]})
    if tool_rules:
        add({'id': 'imported-tools', 'type': 'trace_constraints', **{k: sorted(set(v)) for k, v in tool_rules.items()}})
        profile['requires']['framework_capabilities'] = sorted(set(profile['requires'].get('framework_capabilities', [])) | {'gateway_closed_trace'})
    if reference_tools:
        for name in ('tool_name_multiset_similarity', 'tool_sequence_lcs'):
            oracle.setdefault('metric_rules', {})[name] = {'reference_tools': reference_tools}
            if name not in {m['id'] for m in profile.get('selected_metrics', [])}:
                profile.setdefault('selected_metrics', []).append({'id': name, 'version': '1.0'})
    known = {g['id'] for g in oracle['graders']}
    if any(g['id'] not in known for g in profile['required_graders']):
        raise ValueError('Provide a base oracle for all existing required profile checks, or omit profile_ref for automatic QA grading')
    entries.append(('profile', profile))
    case['profile_ref'] = ref('profile')
    if oracle['graders']:
        entries.append(('oracle', oracle))
        case['oracle_ref'] = ref('oracle')
    return [(kind, validate_asset(kind, value)) for kind, value in entries]
