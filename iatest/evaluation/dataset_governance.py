"""Family-safe partitioning, coverage and deterministic duplicate diagnostics."""
from __future__ import annotations

from collections import Counter, defaultdict
import copy
import difflib
import random
import re
import unicodedata

from iatest.evaluation.contracts import digest


def normalized_text(text):
    return re.sub(r'[\W_]+', '', unicodedata.normalize('NFKC', text).casefold())


def case_fingerprint(case):
    messages = [{**m, 'content': normalized_text(m['content'])} for m in case['input']['messages']]
    return digest({'messages': messages, 'context': case['input'].get('context', {}), 'fixture': case.get('fixture_ref'), 'scenario': case.get('fixture_scenario')})


def validate_families(cases):
    groups = defaultdict(set)
    for case in cases:
        groups[case['family_id']].add(case.get('partition', 'development'))
    if any(len(parts) != 1 for parts in groups.values()):
        raise ValueError('Task family crosses development/calibration/holdout boundaries')
    return {key: next(iter(value)) for key, value in groups.items()}


def split_by_family(cases, *, ratios=None, seed=42):
    ratios = ratios or {'development': .6, 'calibration': .2, 'holdout': .2}
    if set(ratios) != {'development', 'calibration', 'holdout'} or any(type(v) not in (int, float) or v <= 0 for v in ratios.values()) or abs(sum(ratios.values()) - 1) > 1e-9:
        raise ValueError('Partition ratios must be positive and sum to one')
    groups = defaultdict(list)
    for case in cases: groups[case['family_id']].append(case)
    if len(groups) < 3: raise ValueError('Three independent families are required for three separated partitions')
    family_ids = sorted(groups); random.Random(seed).shuffle(family_ids)
    n = len(family_ids)
    development = min(n - 2, max(1, int(n * ratios['development'])))
    calibration = min(n - development - 1, max(1, int(n * ratios['calibration'])))
    assignment = {name: 'development' if index < development else 'calibration' if index < development + calibration else 'holdout' for index, name in enumerate(family_ids)}
    result = [{**copy.deepcopy(case), 'partition': assignment[case['family_id']]} for case in cases]
    validate_families(result)
    return result


def duplicates(cases, *, threshold=.94):
    exact, seen, near = [], {}, []
    strings = []
    for case in cases:
        fingerprint = case_fingerprint(case)
        if fingerprint in seen: exact.append([seen[fingerprint], case['id']])
        else: seen[fingerprint] = case['id']
        text = normalized_text('\n'.join(m['content'] for m in case['input']['messages']))
        # Context/scenario changes are meaningful cases, not wording duplicates.
        basis = digest([case['input'].get('context', {}), case.get('fixture_scenario'), case.get('fixture_ref')])
        for other_id, other_text, other_basis in strings:
            if basis == other_basis and text != other_text and difflib.SequenceMatcher(None, text, other_text, autojunk=False).ratio() >= threshold:
                near.append([other_id, case['id']])
        strings.append((case['id'], text, basis))
    return {'exact': exact, 'near': near[:1000], 'normalization_version': 'NFKC-casefold-punctuation-v1', 'near_threshold': threshold}


def coverage_report(cases, previous=(), *, quotas=None):
    validate_families(cases)
    dimensions = lambda rows, key: dict(Counter(value for case in rows for value in (case.get(key, []) if key == 'tags' else [case.get(key, 'unavailable')])))
    current = {'families': dimensions(cases, 'family_id'), 'tags': dimensions(cases, 'tags'), 'partitions': dimensions(cases, 'partition')}
    old = {'families': dimensions(previous, 'family_id'), 'tags': dimensions(previous, 'tags'), 'partitions': dimensions(previous, 'partition')}
    for key in ('difficulty', 'language', 'source_kind'):
        current[key] = dict(Counter(c.get('provenance', {}).get(key, 'unavailable') for c in cases))
        old[key] = dict(Counter(c.get('provenance', {}).get(key, 'unavailable') for c in previous))
    return {'schema_version': 1, 'case_count': len(cases), 'coverage': current, 'previous_coverage': old,
            'added_families': sorted(set(current['families']) - set(old['families'])),
            'removed_case_ids': sorted({c['id'] for c in previous} - {c['id'] for c in cases}),
            'stable_core_cases': [c['id'] for c in cases if 'regression_core' in c.get('tags', [])],
            'quotas': quotas or {}, 'duplicates': duplicates(cases), 'unavailable_partitions': [p for p in ('development', 'calibration', 'holdout') if not current['partitions'].get(p)]}
