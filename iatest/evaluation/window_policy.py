"""Bounded arrival-cohort window SLOs, shared by live and final evaluation."""
from __future__ import annotations

import copy
from iatest.evaluation.contracts import digest
from iatest.evaluation.schedule import decimal, window_intervals, arrival_bounds, striped_count, scheduled_index


def new_windows(spec):
    rows = {}
    for phase_index, phase in enumerate(spec['phases']):
        if not phase['measurement']: continue
        for index, lower, upper in window_intervals(phase['duration_seconds'], spec['capture']['window_seconds']):
            key = phase['id']+':'+str(index)
            planned = striped_count(spec, *arrival_bounds(phase, lower, upper)) if spec['mode'] == 'open_loop' else 0
            rows[key] = {'id': key, 'phase_id': phase['id'], 'phase_index': phase_index, 'window': index, 'lower': float(lower), 'upper': float(upper), 'planned': planned, 'created': 0, 'ended': 0, 'passed': 0, 'failed': 0, 'completed': 0, 'latency_known': 0, 'slow': 0, 'evidence_sum': 0.0}
    return rows


def membership(spec, phase, elapsed, scheduled=None):
    width = decimal(spec['capture']['window_seconds'])
    if spec['mode'] == 'open_loop':
        index = int((decimal(scheduled_index(phase, scheduled))/(decimal(phase['tasks_per_second'])*width)).to_integral_value(rounding='ROUND_FLOOR'))
    else: index = int((decimal(elapsed)/width).to_integral_value(rounding='ROUND_FLOOR'))
    return phase['id']+':'+str(index)


def admit(rows, spec, key):
    row = rows[key]; row['created'] += 1
    if spec['mode'] == 'closed_loop': row['planned'] += 1


def complete(rows, spec, key, sample):
    row = rows[key]
    row['ended'] += 1
    row['passed'] += sample['quality_verdict'] == 'passed' and sample['remote_status'] == 'completed'
    row['failed'] += sample['quality_verdict'] == 'failed'
    row['evidence_sum'] += sample.get('required_evidence_coverage', 0)
    if sample['remote_status'] == 'completed':
        row['completed'] += 1
        value = sample.get('latency_ms')
        if type(value) in (int, float) and value >= 0:
            row['latency_known'] += 1
            row['slow'] += value > spec['window_gates'].get('max_p95_completed_ms', float('inf'))


def assess(rows, spec, state):
    policy = spec.get('window_gates')
    if not policy: return {'verdict': 'not_applicable', 'windows': [], 'scope': 'per_node_arrival_cohort'}
    results = []
    policy_key = digest(policy)
    for source in rows.values():
        closed = source['phase_index'] < state.get('phase_index', len(spec['phases'])) or source['phase_index'] == state.get('phase_index') and decimal(state.get('phase_elapsed', 0)) >= decimal(source['upper'])
        values = {k:v for k,v in source.items() if not k.startswith('_')}
        cache_key = [policy_key, closed, *values.values()]
        if source.get('_cache_key') == cache_key:
            results.append(source['_cache_result']); continue
        row = values
        n, p, f = row['planned'], row['passed'], row['failed']
        if p+f > n or row['ended'] > row['created']: raise ValueError('Window policy counters are not conserved')
        lower, upper = (p/n, (n-f)/n) if n else (None, None)
        failed, uncertain, reasons = False, False, []
        if n and n < policy.get('min_samples', 1):
            uncertain = True; reasons.append('insufficient_samples')
        elif n:
            if 'min_cohort_success_rate' in policy:
                failed |= upper < policy['min_cohort_success_rate']
                uncertain |= lower < policy['min_cohort_success_rate'] <= upper
                if upper < policy['min_cohort_success_rate']: reasons.append('quality_below_threshold')
            if row['evidence_sum']/n < policy.get('min_required_evidence_coverage', 0):
                uncertain = True; reasons.append('required_evidence_missing')
            if 'max_p95_completed_ms' in policy:
                # Nearest-rank P95 exceeds the limit exactly when too many
                # completed latencies exceed it. Pending tasks count as fast in
                # this conservative failure bound; missing values never pass.
                possible = row['completed']+max(0, row['created']-row['ended'])
                definitely_slow = possible > 0 and row['slow'] > possible-(19*possible+19)//20
                failed |= definitely_slow
                if definitely_slow: reasons.append('p95_above_threshold')
                elif not row['completed'] or row['latency_known'] != row['completed'] or row['ended'] != row['created']:
                    uncertain = True; reasons.append('latency_not_observed')
        verdict = 'not_applicable' if not n else 'failed' if failed else 'inconclusive' if uncertain or not closed else 'passed'
        row.update(closed=closed, cohort={'planned': n, 'assessed': p+f, 'unknown': n-p-f, 'lower': lower, 'upper': upper}, verdict=verdict, reasons=reasons, latency_basis='arrival_cohort_completed_after_drain')
        source['_cache_key'], source['_cache_result'] = cache_key, row
        results.append(row)
    allowed = policy.get('max_consecutive_bad_windows', 0)
    streak = longest = 0; previous_phase = None; uncertain = False; violated = False
    for row in results:
        if row['phase_id'] != previous_phase: streak = 0
        previous_phase = row['phase_id']
        if not row['closed']:
            uncertain |= row['planned'] > 0
            continue
        streak = streak+1 if row['verdict'] == 'failed' else 0
        longest = max(longest, streak)
        violated |= streak > allowed
        uncertain |= row['verdict'] == 'inconclusive'
    return {'verdict': 'failed' if violated else 'inconclusive' if uncertain else 'passed', 'windows': results, 'max_consecutive_bad_windows': longest, 'allowed_consecutive_bad_windows': allowed, 'scope': 'per_node_arrival_cohort', 'policy': copy.deepcopy(policy)}


def rebuild(spec, admissions, samples):
    rows = new_windows(spec)
    by_trial = {s['trial_id']: s for s in samples}
    for slot in admissions:
        if not slot.get('measurement'): continue
        key = slot.get('policy_window')
        if key not in rows: raise ValueError('Window policy admission has no frozen window identity')
        admit(rows, spec, key)
        if slot['trial_id'] in by_trial: complete(rows, spec, key, by_trial[slot['trial_id']])
    return rows
