"""Frozen-case paired differences and family-clustered bootstrap intervals."""
from __future__ import annotations

from collections import defaultdict
import math
import random


def paired_comparison(baseline_rows, candidate_rows, cases, *, baseline_target=None, candidate_target=None, seed=42, resamples=2000):
    if type(resamples) is not int or not 200 <= resamples <= 10000:
        raise ValueError('Bootstrap resamples must be 200–10000')
    def select(rows, target):
        targets = {r['target_id'] for r in rows}
        if target is None:
            if len(targets) != 1: raise ValueError('Select an explicit target for a multi-target comparison')
            target = next(iter(targets))
        if target not in targets: raise ValueError('Comparison target is absent')
        result = {}
        for row in rows:
            if row['target_id'] != target: continue
            key = (row['case_id'], row['repeat_index'])
            if key in result: raise ValueError('Ambiguous duplicate paired trial')
            result[key] = row
        return result
    a, b = select(baseline_rows, baseline_target), select(candidate_rows, candidate_target)
    families = defaultdict(list)
    per_case = []
    total_weight = sum(c.get('weight', 1) for c in cases)
    for case in cases:
        keys = {key for key in a.keys() | b.keys() if key[0] == case['id']}
        from iatest.evaluation.comparison_metrics import metric_differences
        differences = metric_differences([(a.get(key), b.get(key)) for key in sorted(keys)])
        pairs, missing, latency_deltas = [], [], []
        for key in sorted(keys):
            first, second = a.get(key), b.get(key)
            if first is None or second is None or first['quality_verdict'] not in {'passed', 'failed'} or second['quality_verdict'] not in {'passed', 'failed'}:
                missing.append(key[1]); continue
            pairs.append(int(second['quality_verdict'] == 'passed') - int(first['quality_verdict'] == 'passed'))
            x, y = first.get('metrics', {}).get('agent_e2e_ms'), second.get('metrics', {}).get('agent_e2e_ms')
            if type(x) in (int, float) and type(y) in (int, float): latency_deltas.append(y - x)
        delta = sum(pairs) / len(keys) if keys and not missing else None
        row = {'case_id': case['id'], 'family_id': case['family_id'], 'weight': case.get('weight', 1), 'planned_pairs': len(keys), 'assessed_pairs': len(pairs), 'unknown_pairs': len(missing), 'success_delta_percentage_points': 100 * delta if delta is not None else None, 'latency_delta_ms': sum(latency_deltas) / len(latency_deltas) if latency_deltas else None, 'missing_repeat_indices': missing}
        row['metric_deltas'] = differences
        row['cost_delta'] = next((value for value in differences if value['metric_id'] == 'target_cost'), None)
        per_case.append(row)
        families[case['family_id']].append(row)
    complete = all(r['success_delta_percentage_points'] is not None for r in per_case)
    overall = sum(r['weight'] * r['success_delta_percentage_points'] for r in per_case) / total_weight if complete and total_weight else None
    interval = None
    reason = 'requires_at_least_30_independent_task_families' if len(families) < 30 else 'unknown_or_missing_pairs' if not complete else None
    if reason is None:
        rng, estimates = random.Random(seed), []
        groups = list(families.values())
        for _ in range(resamples):
            sample = [row for group in rng.choices(groups, k=len(groups)) for row in group]
            estimates.append(sum(r['weight'] * r['success_delta_percentage_points'] for r in sample) / sum(r['weight'] for r in sample))
        estimates.sort()
        interval = {'confidence': .95, 'lower_percentage_points': estimates[max(0, math.ceil(.025 * resamples) - 1)], 'upper_percentage_points': estimates[max(0, math.ceil(.975 * resamples) - 1)], 'method': 'paired_family_cluster_percentile_bootstrap', 'seed': seed, 'resamples': resamples}
    from iatest.evaluation.comparison_metrics import metric_change_summary
    return {'paired_cases': per_case, 'metric_changes': metric_change_summary(per_case), 'task_families': len(families), 'success_delta_percentage_points': overall, 'confidence_interval': interval, 'interval_unavailable_reason': reason, 'inference': 'descriptive_only' if interval is None else 'family_clustered_estimate', 'relative_change_at_zero_baseline': None}
