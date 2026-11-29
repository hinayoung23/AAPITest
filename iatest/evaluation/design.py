"""Capability-based preparation: inspect targets, compile profiles and design workloads."""
from __future__ import annotations

import copy

from iatest.evaluation.ai import AIRoles
from iatest.evaluation.contracts import obj, array, STRING, IDENTIFIER, number, BOOL, validate_asset, digest
from iatest.evaluation.metrics import REGISTRY, specification
from iatest.evaluation.storage import EvaluationStore, now, write_json
from iatest.execution.control import RunControl


def inspect_target(root, project, reference):
    from iatest.evaluation.adapters import AgentHTTP
    from iatest.evaluation.stdio import StdioAgent
    store = EvaluationStore(root, project)
    kind, target = store.resolve(reference)
    if kind != 'target': raise ValueError('Expected target reference')
    adapter_type = StdioAgent if target['adapter'] == 'stdio' else AgentHTTP
    adapter = adapter_type(root, project, target, RunControl(timeout_seconds=15, max_requests=2))
    try:
        capabilities = adapter.capabilities()
        return {'target_id': target['id'], 'target_version': target['version'], 'adapter': target['adapter'], 'capabilities': capabilities, 'network_check': 'passed' if target['adapter'] != 'stdio' else 'enrolled_runner', 'task_dispatched': False, 'checked_at': now()}
    finally: adapter.close()


def compile_profile(template, target, *, business_type='answer', fixture=None):
    tools = bool(fixture and fixture.get('handler_ref') == 'shop.fixture_v1' and target['capabilities'].get('controlled_tools'))
    metrics, unavailable = [], []
    for entry in template['metrics']:
        name = entry['metric_id']
        if name not in REGISTRY or entry['version'] != REGISTRY[name]['version']:
            unavailable.append({'metric_id': name, 'reason': 'needs_implementation'}); continue
        spec = specification(name)
        if any('gateway_observed' in r['authorities'] for r in spec['requires']) and not tools:
            unavailable.append({'metric_id': name, 'reason': 'controlled_gateway_not_available'}); continue
        if spec['scope'] in {'window', 'session'}:
            unavailable.append({'metric_id': name, 'reason': 'workload_scope'}); continue
        metrics.append({'id': name, 'version': REGISTRY[name]['version']})
    if not metrics: metrics = [{'id': 'completion_rate', 'version': '1.0'}]
    profile = {'schema_version': 1, 'id': 'profile-' + digest([template['id'], target['adapter'], business_type, tools])[:16],
               'version': 'template-' + digest(template)[:16], 'evaluation_modes': ['active', 'passive', 'replay'] if not tools else ['active', 'replay'],
               'purposes': ['diagnostic', 'release_gate'] if tools else ['diagnostic'],
               'requires': {'target_capabilities': ['multi_turn', 'controlled_tools'] if tools else [], 'framework_capabilities': ['independent_business_query', 'gateway_closed_trace'] if tools else []},
               'required_graders': [{'id': 'business-state', 'dimension': 'business'}, {'id': 'tool-policy', 'dimension': 'tool'}, {'id': 'output-binds-state', 'dimension': 'instruction'}] if tools else [],
               'dimension_weights': {'business': .6, 'tool': .25, 'instruction': .15} if tools else {'answer': 1},
               'selected_metrics': metrics, 'critical_metrics': ['forbidden_attempt_rate', 'duplicate_side_effect_rate', 'order_constraint_pass_rate'] if tools else [],
               'missing_required': 'inconclusive'}
    from iatest.evaluation.thresholds import project_thresholds
    reference = 'assets/agent/metric-templates/'+template['id']+'.json'
    profile.update(metric_template_ref=reference, dependency_pins={reference: digest(template)}, metric_thresholds=project_thresholds(template, [m['id'] for m in metrics]))
    validate_asset('profile', profile)
    return profile, unavailable


def prepare_target(root, project, target_ref, template_ref, *, business_type='answer', fixture_ref=None, gateway_factory=None, client_factory=None):
    from iatest.evaluation.sources import refresh_template
    store = EvaluationStore(root, project)
    summary = inspect_target(root, project, target_ref)
    _, target = store.resolve(target_ref)
    basis = store.freeze(template_ref)
    for ref in [target_ref, *([fixture_ref] if fixture_ref else [])]:
        extra = store.freeze(ref)
        basis['assets'].update(extra['assets']); basis['active_dependencies'].update(extra['active_dependencies'])
    basis['sha256'] = digest({ref: row['sha256'] for ref, row in basis['assets'].items()})
    operation = store.operation('preparation', {'target_ref': target_ref, 'template_ref': template_ref})
    write_json(store.run_directory(operation, operation=True) / 'manifest.json', basis, immutable=True)
    options = {'discover': True, 'activate': False, 'gateway_factory': gateway_factory, 'target_summary': {**summary, 'business_type': business_type}}
    if client_factory: options['client_factory'] = client_factory
    researched = refresh_template(root, project, template_ref, **options)
    candidate = read_candidate(store, researched['id'])
    template = candidate['metric_template']
    fixture = store.resolve(fixture_ref)[1] if fixture_ref else None
    profile, unavailable = compile_profile(template, target, business_type=business_type, fixture=fixture)
    profile['dependency_pins'][template['source_registry_ref']] = digest(candidate['source_registry'])
    stored = store.import_asset('profile', profile, activate=False)
    write_json(store.run_directory(operation, operation=True) / 'candidate.json', {**candidate, 'profiles': [profile]}, immutable=True)
    state = 'validated' if researched['state'] in {'validated', 'activated', 'no_metric_change'} else researched['state']
    result = {'id': operation, 'state': state, 'candidate': researched['candidate'], 'target_check': summary, 'template_candidate': researched, 'profile_candidate': stored, 'unavailable_metrics': unavailable, 'supports_release_gate': bool(profile['required_graders']), 'release_gate_ready': False, 'next_required': ['dataset_with_verified_oracles', 'suite_preflight']}
    store.candidate(operation, result)
    write_json(store.run_directory(operation, operation=True) / 'preparation.json', result, immutable=True)
    store.ledger.put('preparations', operation, result)
    store.save_operation(operation, {'lifecycle': 'completed', **result})
    return result


def read_candidate(store, operation_id):
    from iatest.evaluation.storage import read_json
    return read_json(store.run_directory(operation_id, operation=True) / 'candidate.json', 67108864)


def design_workload(root, project, dataset_ref, target_ref, *, budget, objective, template_ref=None, observed_trial_ms=None, gateway_factory=None):
    from iatest.evaluation.workload import validate_workload
    store = EvaluationStore(root, project)
    operation = store.operation('workload_designer', {'dataset_ref': dataset_ref, 'target_ref': target_ref, 'objective': objective})
    target = store.resolve(target_ref)[1]
    dataset = store.resolve(dataset_ref)[1]
    schema = obj({'mode': {'enum': ['closed_loop', 'open_loop']}, 'max_inflight_remote': number(1, 32, True),
                  'phases': array(obj({'id': IDENTIFIER, 'duration_seconds': number(.01, 604800), 'measurement': BOOL, 'users': number(1, 32, True), 'tasks_per_second': number(.001, 1000)}, ('id', 'duration_seconds', 'measurement')), 20, 1),
                  'reason': STRING}, ('mode', 'max_inflight_remote', 'phases', 'reason'))
    proposal = AIRoles(store, operation, gateway_factory=gateway_factory).ask('workload_designer', 'Design a bounded task-level workload from target capabilities, observed task duration and the hard caller budget. Include warmup, measurement and recovery as applicable. Choose users for closed_loop or tasks_per_second for open_loop. Do not exceed duration/trial caps; no changes to task facts or oracle.', {'objective': objective, 'capabilities': target['capabilities'], 'observed_trial_ms': observed_trial_ms, 'hard_budget': budget, 'case_count': len(dataset['cases'])}, schema)
    duration = sum(p['duration_seconds'] for p in proposal['phases'])
    if duration + 120 > budget['timeout_seconds']:
        raise ValueError('AI workload exceeds caller duration/drain budget')
    from iatest.evaluation.schedule import arrival_total
    if proposal['mode'] == 'open_loop' and sum(arrival_total(p) for p in proposal['phases']) > budget['max_trials']:
        raise ValueError('AI arrivals exceed task budget')
    value = {'schema_version': 1, 'id': 'workload-ai-' + operation[-12:], 'version': '1', 'workload_kind': 'soak' if duration >= 3600 else 'concurrency',
             'mode': proposal['mode'], 'evaluation_mode': 'active', 'purpose': 'diagnostic', 'dataset_ref': dataset_ref, 'target_refs': [target_ref],
             'seed': 42, 'case_selection': 'frozen_case_weights', 'session_policy': 'isolated_per_trial', 'phases': proposal['phases'], 'think_seconds': 1,
             'max_inflight_remote': proposal['max_inflight_remote'], 'trial_budget': {'timeout_ms': 60000, 'max_tool_calls': 10},
             'chunk': {'admission_seconds': 300, 'max_trials': 10000, 'plan_budget': {'timeout_seconds': 900, 'max_requests': 100000, 'max_evidence_bytes': 67108864}},
             'session_budget': budget, 'capture': {'max_trial_bytes': 65536, 'window_seconds': 300, 'preserve_required_evidence': True}, 'judging': {'mode': 'off', 'sample_rate': 0},
             'stop': {'on_critical_violation': True, 'drain_timeout_seconds': 120}, 'gates': {'critical_violations_max': 0, 'critical_metric_unknown_max': 0, 'min_measurement_coverage': .99},
             'queue': {'capacity': 0, 'overflow': 'dropped_local'}}
    if template_ref: value['metric_template_ref'] = template_ref
    validate_workload(value)
    candidate = store.import_asset('workload', value, activate=False)
    return store.save_operation(operation, {'lifecycle': 'completed', 'state': 'validated', 'candidate': candidate, 'reason': proposal['reason']})
