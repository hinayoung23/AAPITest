"""Versioned window/session MetricResults from framework-owned cohort facts."""
from iatest.evaluation.metrics import REGISTRY, specification, dependency_order, result_document, requirement_gaps
from iatest.evaluation.runtime_contracts import validate_runtime


def task_results(samples):
    known = lambda s: s['quality_verdict'] == 'failed' or s['quality_verdict'] == 'passed' and s['remote_status'] == 'completed'
    return [result_document('task_success', status='graded' if known(s) else 'not_observed', value=int(s['quality_verdict'] == 'passed' and s['remote_status'] == 'completed'), assessed=int(known(s))) for s in samples]


def evaluate_scope(scope, facts, *, dependencies=None, selected=None, trace=None):
    """No target metadata/quality score enters this context. Child results are checked."""
    if scope not in {'window', 'session'}: raise ValueError('Expected window/session metric scope')
    dependencies = dependencies or {}
    selected = selected if selected is not None else [name for name in REGISTRY if specification(name)['scope'] == scope]
    if any(specification(name)['scope'] != scope for name in selected): raise ValueError('Metric selected in the wrong aggregation scope')
    order = dependency_order(selected, scope=scope)
    for name, children in dependencies.items():
        for child in children:
            validate_runtime('metric_result', child)
            if child['metric_id'] != name or child['version'] != specification(name)['version']:
                raise ValueError('Aggregate dependency identity/version differs')
    n = facts['cohort']['planned']
    rows = {}
    for name in order:
        spec = specification(name)
        if spec['scope'] != scope: continue
        missing_facts = requirement_gaps(spec, {'facts': facts})
        if missing_facts:
            rows[name] = result_document(name, planned=n, details={'missing': missing_facts}, trace=trace)
            continue
        missing = [dep for dep in spec['depends_on'] if dep not in rows and dep not in dependencies]
        if missing:
            rows[name] = result_document(name, details={'missing_dependencies': missing}, trace=trace)
            continue
        planned, assessed, value = n, n, None
        cohort_metric = name in {'window_cohort_success_rate', 'cohort_success_rate'}
        details = {'aggregation_version': 'frozen-cohort-v3', 'duration_seconds': facts.get('duration_seconds'), 'cohort': facts['cohort'], 'dependency_versions': {dep: specification(dep)['version'] for dep in spec['depends_on']}}
        duration = facts.get('duration_seconds', 0)
        if name in {'window_cohort_success_rate', 'cohort_success_rate'}:
            assessed = facts['cohort']['assessed']; value = facts['cohort']['lower'] if assessed == n else None
            details.update(numerator=facts['cohort']['passed'], lower=facts['cohort']['lower'], upper=facts['cohort']['upper'])
        elif name == 'window_evidence_coverage':
            value = facts.get('required_evidence_coverage')
        elif name in {'measurement_coverage', 'arrival_coverage'}:
            if name == 'arrival_coverage' and facts.get('mode') != 'open_loop':
                rows[name] = result_document(name, status='not_applicable', planned=0, assessed=0, trace=trace, details={'reason': 'closed_loop_has_no_fixed_arrival_schedule'}); continue
            planned = assessed = 1; value = facts.get(name)
        elif name in {'p50_completed_ms', 'p95_completed_ms'}:
            from iatest.evaluation.grading import nearest_rank
            durations = facts.get('completed_latencies', [])
            planned = assessed = len(durations); value = nearest_rank(durations, .5 if name.startswith('p50') else .95)
            details.update(distribution='completed_only', completed_samples=len(durations), cohort_planned=n)
        else:
            field = {'scheduled_tasks_per_second': 'planned_arrivals', 'offered_tasks_per_second': 'offered', 'admitted_tasks_per_second': 'created', 'completed_tasks_per_second': 'completed', 'successful_tasks_per_second': 'passed_in_window', 'session_successful_tasks_per_second': 'passed_in_window'}[name]
            amount = facts.get(field)
            details.update(numerator=amount, denominator_unit='seconds', provisional_lower=amount / duration if type(amount) in (int, float) and duration else None)
            if field == 'planned_arrivals' and facts.get('mode') != 'open_loop':
                rows[name] = result_document(name, status='not_applicable', planned=0, assessed=0, trace=trace, details={'reason': 'closed_loop_has_no_fixed_arrival_schedule'}); continue
            if type(amount) in (int, float) and duration: value = amount / duration
            if field == 'passed_in_window':
                completed = facts.get('completion_cohort', facts['cohort'])
                planned, assessed = completed['planned'], completed['assessed']
                details['completion_cohort'] = completed
                if completed['unknown']: value = None
        if facts.get('complete') is False:
            value = None
            if not cohort_metric: assessed = 0
            details['reason'] = 'incomplete_collection_or_missing_node'
            details['denominator_status'] = 'known' if facts.get('denominator_known', True) else 'observed_subset_only'
        unavailable = [dep for dep in spec['depends_on'] if any(r['status'] not in {'graded', 'not_applicable'} for r in dependencies.get(dep, []))]
        if name == 'successful_tasks_per_second' and 'completion_cohort' in facts:
            unavailable = [] if not facts['completion_cohort']['unknown'] else ['task_success']
        if unavailable:
            value = None
            details['unavailable_dependencies'] = unavailable
        if value is None and assessed == planned and planned and not cohort_metric: assessed = 0
        rows[name] = result_document(name, status='graded' if value is not None else 'not_applicable' if not planned else 'not_observed', value=value, planned=planned, assessed=assessed, details=details, trace=trace)
        if 'lower' in details:
            rows[name].update(lower=details['lower'], upper=details['upper'])
        if facts.get('denominator_known') is False:
            rows[name].update(lower=None, upper=None)
    return [rows[name] for name in selected]
