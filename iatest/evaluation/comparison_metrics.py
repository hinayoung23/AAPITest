"""Compare the full metric union without inventing values for missing evidence."""
from __future__ import annotations

import math


def _metrics(row):
    if not row: return {}
    result = {m['metric_id']: m for m in row.get('metric_results', [])}
    for name, value in row.get('metrics', {}).items():
        if name in result:
            if name == 'target_cost' and isinstance(value, dict):
                result[name] = {**value, **result[name]}
            continue
        if isinstance(value, dict) and 'value' in value:
            result[name] = {**value, 'raw_value': value['value'], 'status': 'graded' if value['value'] is not None else 'not_observed'}
        elif value is None or type(value) in (int, float):
            result[name] = {'raw_value': value, 'status': 'graded' if value is not None else 'not_observed'}
    return result


def metric_differences(pairs):
    values = [(_metrics(a), _metrics(b)) for a, b in pairs]
    names = sorted({name for a, b in values for name in a.keys() | b.keys()})
    result = []
    for name in names:
        differences, first_values, second_values, reasons = [], [], [], set()
        metadata = {'baseline': [], 'candidate': []}
        for first, second in values:
            a, b = first.get(name), second.get(name)
            keys = ('version', 'unit', 'direction', 'method', 'currency', 'price_version', 'source', 'estimated')
            valid = lambda value: type(value) in (int, float) and math.isfinite(value)
            for side, item, numbers in (('baseline', a, first_values), ('candidate', b, second_values)):
                if item is None: continue
                info = {key: item[key] for key in keys if key in item}
                info['provenance'] = [{key:p[key] for key in ('authority','collector','mapping_version') if key in p} for p in item.get('provenance',[])]
                if info not in metadata[side]: metadata[side].append(info)
                if valid(item.get('raw_value')) and item.get('status') == 'graded': numbers.append(item['raw_value'])
            if a is None or b is None:
                reasons.add('added' if a is None and b is not None else 'removed' if b is None and a is not None else 'missing_pair')
                continue
            x, y = a.get('raw_value'), b.get('raw_value')
            if not valid(x) or not valid(y) or a.get('status') != 'graded' or b.get('status') != 'graded':
                reasons.add('not_observed'); continue
            mismatches = [key for key in keys if a.get(key) != b.get(key)]
            if name == 'target_cost' and (not a.get('currency') or not b.get('currency')):
                mismatches.append('currency_unknown')
            if a.get('provenance') != b.get('provenance'):
                # Timestamps and trial paths may differ; measurement authority
                # and collector identity determine comparability.
                authority = lambda item: sorted({(p.get('authority', ''), p.get('collector', '')) for p in item.get('provenance', [])})
                if authority(a) != authority(b): mismatches.append('provenance')
            if mismatches:
                reasons.update(key + '_changed' for key in mismatches); continue
            differences.append(y-x)
        complete = len(differences) == len(pairs) and bool(pairs)
        reasons = sorted(reasons)
        status = 'comparable' if complete else 'added' if reasons == ['added'] else 'removed' if reasons == ['removed'] else 'not_observed' if reasons == ['not_observed'] else 'not_comparable'
        result.append({'metric_id': name, 'status': status, 'planned_pairs': len(pairs), 'assessed_pairs': len(differences), 'unknown_pairs': len(pairs)-len(differences),
            'baseline_mean': sum(first_values)/len(first_values) if len(first_values)==len(pairs) and pairs else None,
            'candidate_mean': sum(second_values)/len(second_values) if len(second_values)==len(pairs) and pairs else None,
            'delta': sum(differences)/len(differences) if complete else None,
            'relative_change': (sum(second_values)-sum(first_values))/sum(first_values) if complete and sum(first_values) else None,
            'metadata': metadata, 'reasons': reasons})
    return result


def metric_change_summary(cases):
    result = {name: {} for name in ('added', 'removed', 'not_comparable', 'not_observed')}
    for case in cases:
        for metric in case['metric_deltas']:
            if metric['status'] in result:
                entry=result[metric['status']].setdefault(metric['metric_id'],{'metric_id':metric['metric_id'],'case_ids':[],'reasons':[]})
                entry['case_ids'].append(case['case_id'])
                entry['reasons']=sorted(set(entry['reasons'])|set(metric['reasons']))
    return {key:list(value.values()) for key,value in result.items()}
