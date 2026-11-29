"""Frozen template policies are additional constraints; none weakens a gate."""
from __future__ import annotations

import copy
from iatest.evaluation.contracts import digest
from iatest.evaluation.metrics import REGISTRY, SEMANTIC, specification, validate_template


def project_thresholds(template, selected=None):
    selected = set(selected) if selected is not None else None
    rules = []
    for entry in template['metrics']:
        name, threshold = entry['metric_id'], entry.get('threshold')
        if threshold is None or selected is not None and name not in selected: continue
        if name not in REGISTRY or entry['version'] != REGISTRY[name]['version']:
            raise ValueError('Threshold requires an implemented metric/version: '+name)
        if entry['direction'] not in {'higher_is_better', 'lower_is_better'} or entry['direction'] != specification(name)['direction']:
            raise ValueError('Threshold direction is not executable: '+name)
        rules.append({'metric_id': name, 'version': entry['version'], 'direction': entry['direction'], **copy.deepcopy(threshold), 'template_ref': 'assets/agent/metric-templates/'+template['id']+'.json', 'template_sha256': digest(template), 'source_registry_ref': template['source_registry_ref']})
    return rules


def bind_profile(manifest, root_spec, profile):
    from iatest.evaluation.service import frozen_value
    profile = copy.deepcopy(profile)
    selected = {m['id'] for m in profile.get('selected_metrics', [])}
    rules = []
    own = profile.get('metric_template_ref')
    for reference in dict.fromkeys(r for r in (root_spec.get('metric_template_ref'), own) if r):
        template = frozen_value(manifest, reference)
        unsupported = validate_template(copy.deepcopy(template), frozen_value(manifest, template['source_registry_ref']))
        if unsupported and root_spec['purpose'] == 'release_gate':
            raise ValueError('Release threshold template contains unimplemented metrics')
        projected = project_thresholds(template, selected)
        if reference == own and 'metric_thresholds' in profile and digest(projected) != digest(profile['metric_thresholds']):
            raise ValueError('Profile threshold projection differs from its frozen template')
        rules.extend(projected)
    if profile.get('metric_thresholds') and not own:
        raise ValueError('Profile threshold rules require a frozen metric template')
    profile['metric_thresholds'] = list({digest(rule): rule for rule in rules}.values())
    if root_spec['purpose'] == 'release_gate' and any(r['metric_id'] in SEMANTIC for r in rules):
        if root_spec.get('judge', {}).get('mode') != 'calibrated_gate' or not manifest.get('calibration'):
            raise ValueError('Semantic thresholds require an explicitly calibrated gate')
    return profile


def combine_gate(verdict, results, *, purpose):
    if purpose == 'diagnostic': return 'not_evaluated'
    if verdict == 'failed' or any(r['status'] == 'failed' for r in results): return 'failed'
    if verdict != 'passed' or any(r['status'] == 'inconclusive' for r in results): return 'inconclusive'
    return 'passed'


def evaluate_threshold(rule, metric):
    status, reason = 'inconclusive', 'metric_not_observed'
    lower = upper = None
    if metric and metric.get('version', rule['version']) == rule['version']:
        if metric.get('status') == 'graded' and type(metric.get('raw_value')) in (int, float):
            lower = upper = metric['raw_value']
        else:
            lower, upper = metric.get('lower'), metric.get('upper')
        limit = rule['value']
        if rule['direction'] == 'higher_is_better':
            if upper is not None and upper < limit: status = 'failed'
            elif lower is not None and lower >= limit: status = 'passed'
        else:
            if lower is not None and lower > limit: status = 'failed'
            elif upper is not None and upper <= limit: status = 'passed'
        reason = 'bounds_cross_threshold' if status == 'inconclusive' else 'frozen_template_threshold'
    if status == 'failed' and rule['metric_id'] in {'required_evidence_coverage','window_evidence_coverage','measurement_coverage','arrival_coverage'}:
        status, reason = 'inconclusive', 'measurement_or_evidence_coverage_insufficient'
    return {**rule, 'status': status, 'lower': lower, 'upper': upper, 'reason': reason}


def trial_thresholds(row, profile, *, purpose):
    metrics = {m['metric_id']: m for m in row.get('metric_results', row.get('metric_results_summary', []))}
    results = [evaluate_threshold(rule, metrics.get(rule['metric_id'])) for rule in profile.get('metric_thresholds', []) if specification(rule['metric_id'])['scope'] == 'trial']
    row['threshold_results'] = results
    row['gate_verdict'] = combine_gate(row['gate_verdict'], results, purpose=purpose)
    return row


def summary_thresholds(summary, profile, rows, *, purpose):
    metrics = {m['metric_id']: m for m in summary.get('metric_results', [])}
    results = []
    for rule in profile.get('metric_thresholds', []):
        scope = specification(rule['metric_id'])['scope']
        if scope == 'run': results.append(evaluate_threshold(rule, metrics.get(rule['metric_id'])))
        elif scope == 'trial':
            outcomes = []
            for row in rows:
                # A compact terminal record retains the already proven failure.
                recorded = next((r for r in row.get('threshold_results', []) if all(r.get(k) == v for k, v in rule.items())), None)
                measured = {m['metric_id']: m for m in row.get('metric_results', row.get('metric_results_summary', []))}
                outcomes.append(recorded if recorded and recorded['status'] == 'failed' else evaluate_threshold(rule, measured.get(rule['metric_id'])))
            results.append({**rule, 'status': 'failed' if any(r['status'] == 'failed' for r in outcomes) else 'inconclusive' if not outcomes or any(r['status'] == 'inconclusive' for r in outcomes) else 'passed', 'planned': len(rows), 'failed': sum(r['status'] == 'failed' for r in outcomes), 'unknown': sum(r['status'] == 'inconclusive' for r in outcomes)})
    summary['threshold_results'] = results
    summary['gate_verdict'] = combine_gate(summary['gate_verdict'], results, purpose=purpose)
    return summary


WORKLOAD_ADAPTERS = {'success_rate', 'required_evidence_coverage', 'quality_pass_rate', 'verdict_coverage', 'completion_rate', 'target_error_rate', 'timeout_rate', 'cancelled_rate'}


def workload_rules(manifest, spec, profiles):
    from iatest.evaluation.service import frozen_value
    rules = [r for profile in profiles.values() for r in profile.get('metric_thresholds', [])]
    if spec.get('metric_template_ref'):
        template = frozen_value(manifest, spec['metric_template_ref'])
        rules += [r for r in project_thresholds(template) if specification(r['metric_id'])['scope'] in {'window', 'session'}]
    rules = list({digest(r): r for r in rules}.values())
    for rule in rules:
        if specification(rule['metric_id'])['scope'] == 'run' and rule['metric_id'] not in WORKLOAD_ADAPTERS:
            raise ValueError('Metric threshold has no workload adapter: '+rule['metric_id'])
    return rules


def workload_thresholds(manifest, spec, profiles, report, samples):
    cohort = report['cohort']; n = cohort['planned']
    known_denominator = spec['mode'] == 'open_loop' or report.get('coverage_complete', True)
    session = {m['metric_id']: m for m in report.get('metric_results', [])}
    results = []
    for rule in workload_rules(manifest, spec, profiles):
        name, scope = rule['metric_id'], specification(rule['metric_id'])['scope']
        if scope == 'trial':
            subset = [s for s in samples if s.get('measurement')]
            rows = [{'metric_results': s.get('threshold_metrics', []), 'threshold_results': s.get('threshold_results', [])} for s in subset]
            temporary = summary_thresholds({'gate_verdict':'passed'}, {'metric_thresholds':[rule]}, rows, purpose='release_gate')
            result = temporary['threshold_results'][0]
            # Missing created/scheduled tasks are never invented as graded trials.
            result['unknown'] += max(0, n-len(subset))
            if result['unknown'] and result['status'] == 'passed': result['status'] = 'inconclusive'
        elif scope == 'run':
            lower = upper = None
            if n and known_denominator:
                if name == 'success_rate': lower, upper = cohort['lower'], cohort['upper']
                elif name == 'required_evidence_coverage': lower = report['required_evidence_coverage']; upper = min(1, lower+cohort['missing_samples']/n)
                elif name == 'quality_pass_rate':
                    count = cohort['assessed']; lower = upper = cohort['passed']/count if count else None
                elif name == 'verdict_coverage': lower = upper = cohort['assessed']/n
                else:
                    predicates = {'completion_rate': lambda s:s['remote_status']=='completed', 'timeout_rate':lambda s:s.get('reason_code')=='timeout', 'cancelled_rate':lambda s:s.get('reason_code')=='cancelled', 'target_error_rate':lambda s:s['remote_status']=='failed' or s.get('reason_code') in {'target_http_error','rate_limited','protocol_error','target_process_exited'}}
                    observed = [s for s in samples if s.get('measurement')]
                    lower = sum(predicates[name](s) for s in observed)/n
                    upper = min(1, lower+cohort['missing_samples']/n)
            result = evaluate_threshold(rule, {'lower':lower,'upper':upper})
            result['adaptation'] = 'workload_full_cohort_v1'
        elif scope == 'session': result = evaluate_threshold(rule, session.get(name))
        else:
            windows = report.get('windows', [])
            if not windows and report.get('measurement_windows'):
                windows = [w for node in report['measurement_windows'] for w in node['windows']]
            outcomes = [evaluate_threshold(rule, next((m for m in w['metric_results'] if m['metric_id']==name), None)) for w in windows]
            result = {**rule, 'status':'failed' if any(r['status']=='failed' for r in outcomes) else 'inconclusive' if not outcomes or any(r['status']=='inconclusive' for r in outcomes) else 'passed', 'windows':len(outcomes)}
        results.append(result)
    report['threshold_results'] = results
    report['gate_verdict'] = combine_gate(report['gate_verdict'], results, purpose=spec['purpose'])
    if 'gate_without_resource_check' in report:
        report['gate_without_resource_check'] = combine_gate(report['gate_without_resource_check'], results, purpose=spec['purpose'])
    return report
