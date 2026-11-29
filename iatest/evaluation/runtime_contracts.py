"""Strict runtime documents shared by collectors, graders and import adapters."""
from __future__ import annotations

from iatest.core.schema import schema_errors
from iatest.evaluation.contracts import obj, array, number, STRING, IDENTIFIER, BOOL, OBJECT, bounded, PROTOCOL, INPUT, MESSAGE, TRIAL_BUDGET, CAPABILITIES, GROUPS, ASSET_SCHEMAS, CASE, GRADER

AUTHORITY = {'enum': ['framework_observed', 'gateway_observed', 'target_reported']}
COMPLETENESS = {'enum': ['complete', 'partial', 'unknown', 'unavailable']}
SHA = {'type': 'string', 'pattern': '^[a-f0-9]{64}$'}
EVIDENCE_REF = obj({'path': STRING, 'sha256': SHA, 'scope': {'enum': ['trial', 'run', 'operation']}, 'authority': AUTHORITY}, ('path', 'sha256', 'scope', 'authority'))
PROVENANCE = obj({'authority': AUTHORITY, 'collector': STRING, 'observed_at': {'type': ['string', 'null']}, 'mapping_version': STRING}, ('authority', 'collector', 'observed_at', 'mapping_version'))
EVENT = obj({'schema_version': {'const': 1}, 'trial_id': IDENTIFIER, 'observed_seq': number(1, 10000000, True), 'type': STRING, 'authority': AUTHORITY, 'observed_at': STRING, 'elapsed_ms': number(), 'payload': OBJECT}, ('schema_version', 'trial_id', 'observed_seq', 'type', 'authority', 'observed_at', 'elapsed_ms', 'payload'))
TRACE_MESSAGE = obj({
    'role': {'enum': ['system', 'developer', 'user', 'assistant', 'tool']}, 'content': STRING,
    'id': {'type': ['string', 'null']}, 'request_id': {'type': ['string', 'null']},
    'authority': AUTHORITY, 'observed_seq': number(1, 10000000, True),
    'source_kind': {'enum': ['snapshot', 'remote_event']},
    'delivery_status': {'enum': ['dispatching', 'authorized_for_dispatch', None]},
    'requirement_revision': {'type': ['integer', 'null'], 'minimum': 1},
    'name': STRING, 'metadata': OBJECT,
}, ('role', 'content', 'authority'))
TRACE_HANDOFF = obj({
    **{key: STRING for key in ('handoff_id', 'correlation_id', 'sender', 'recipient', 'target_ref', 'error')},
    'context': OBJECT, 'output': obj({'text': STRING, 'data': OBJECT}),
    'status': {'enum': ['completed', 'failed', 'cancelled', 'error']}, 'duration_ms': number(),
    'resource_status': {'enum': ['released', 'pending_reconciliation']},
}, ('handoff_id', 'correlation_id', 'recipient', 'status'))
TRACE_TIMING = obj({
    **{key: {'type': ['number', 'null'], 'minimum': 0} for key in ('agent_e2e_ms', 'ttft_ms', 'queued_ms', 'total_ms')},
    'phases': obj({key: number() for key in ('preparation_ms', 'user_driver_ms', 'tool_quiesce_ms', 'rule_grading_ms', 'cleanup_ms')}),
    'source': STRING, 'ttft_observation': STRING, 'raw': OBJECT,
})
TRACE = obj({
    'schema_version': {'const': 1}, 'trace_id': IDENTIFIER, 'run_id': IDENTIFIER, 'trial_id': IDENTIFIER,
    'session_id': {'type': ['string', 'null']}, 'mapping_version': STRING, 'raw_sha256': SHA,
    'messages': array(TRACE_MESSAGE, 1000), 'final_output': obj({'text': STRING, 'data': OBJECT}), 'tool_events': array(EVENT, 10000),
    'handoffs': array(TRACE_HANDOFF, 1000), 'timing': TRACE_TIMING, 'usage': OBJECT,
    'evidence_refs': array(EVIDENCE_REF, 1000), 'provenance': {'type': 'object', 'additionalProperties': PROVENANCE},
    'completeness': obj({key: COMPLETENESS for key in ('messages', 'tools', 'usage', 'timing', 'handoffs')}),
    'gaps': array(STRING, 100),
}, ('schema_version', 'trace_id', 'run_id', 'trial_id', 'session_id', 'mapping_version', 'raw_sha256', 'messages', 'final_output', 'tool_events', 'handoffs', 'timing', 'usage', 'evidence_refs', 'provenance', 'completeness', 'gaps'))
REQUIREMENT = obj({'path': STRING, 'authorities': array(AUTHORITY, 3, 1), 'completeness': COMPLETENESS}, ('path', 'authorities', 'completeness'))
METRIC_SPEC = obj({
    'schema_version': {'const': 1}, 'metric_id': IDENTIFIER, 'version': STRING, 'dimension': IDENTIFIER,
    'method': {'enum': ['deterministic', 'llm_judge', 'derived']}, 'scope': {'enum': ['trial', 'run', 'window', 'session']},
    'requires': array(REQUIREMENT, 100), 'depends_on': array(IDENTIFIER, 100), 'provides_derived': array(IDENTIFIER, 100),
    'unit': STRING, 'direction': {'enum': ['higher_is_better', 'lower_is_better', 'none']},
    'normalization_version': STRING, 'default_role': {'enum': ['diagnostic', 'advisory', 'hard_gate']},
    'supported_profiles': array(STRING, 100), 'aggregation': STRING, 'expected_cost_class': {'enum': ['constant', 'linear', 'model']},
}, ('schema_version', 'metric_id', 'version', 'dimension', 'method', 'scope', 'requires', 'depends_on', 'provides_derived', 'unit', 'direction', 'normalization_version', 'default_role', 'supported_profiles', 'aggregation', 'expected_cost_class'))
METRIC_RESULT = obj({
    'schema_version': {'const': 1}, 'metric_id': IDENTIFIER, 'version': STRING,
    'scope': {'enum': ['trial', 'run', 'window', 'session']},
    'status': {'enum': ['not_selected', 'not_applicable', 'not_observed', 'pending', 'graded', 'error']},
    'raw_value': {'type': ['number', 'null']}, 'unit': STRING,
    'direction': {'enum': ['higher_is_better', 'lower_is_better', 'none']}, 'display_score': {'type': ['number', 'null']},
    'evidence_refs': array(EVIDENCE_REF, 1000), 'provenance': array(PROVENANCE, 100),
    'method': {'enum': ['deterministic', 'llm_judge', 'derived']}, 'error': {'type': ['string', 'null']},
    'grade_revision': number(1, 1000000, True), 'planned': number(0, 10000000, True),
    'assessed': number(0, 10000000, True), 'unknown': number(0, 10000000, True),
    'lower': {'type': ['number', 'null']}, 'upper': {'type': ['number', 'null']}, 'details': OBJECT,
}, ('schema_version', 'metric_id', 'version', 'status', 'raw_value', 'unit', 'direction', 'display_score', 'evidence_refs', 'provenance', 'method', 'error', 'grade_revision', 'planned', 'assessed', 'unknown', 'lower', 'upper', 'details'))
VIEW_QUOTE = obj({'view_id': IDENTIFIER, 'view_sha256': SHA, 'source_path': STRING, 'start': number(0, 1000000, True), 'end': number(0, 1000000, True), 'quote': STRING, 'dimension': IDENTIFIER}, ('view_id', 'view_sha256', 'source_path', 'start', 'end', 'quote', 'dimension'))
GRADE_REVISION = obj({
    'schema_version': {'const': 1}, 'id': IDENTIFIER, 'run_id': IDENTIFIER, 'trial_id': IDENTIFIER,
    'revision': number(1, 1000000, True), 'previous_sha256': SHA, 'actor': STRING, 'reason': STRING,
    'created_at': STRING, 'rubric_sha256': SHA, 'model_snapshot': OBJECT, 'view_sha256': SHA,
    'evidence_sha256': SHA, 'previous_grade': OBJECT, 'grade': OBJECT,
}, ('schema_version', 'id', 'run_id', 'trial_id', 'revision', 'previous_sha256', 'actor', 'reason', 'created_at', 'rubric_sha256', 'model_snapshot', 'view_sha256', 'evidence_sha256', 'previous_grade', 'grade'))
SCHEMAS = {'event': EVENT, 'canonical_trace': TRACE, 'metric_spec': METRIC_SPEC, 'metric_result': METRIC_RESULT, 'grade_revision': GRADE_REVISION}
REMOTE_ID = {'type': 'string', 'pattern': '^[A-Za-z0-9][A-Za-z0-9_.-]{0,159}$'}
OUTPUT = obj({'text': STRING, 'data': OBJECT})
NULLABLE_OBJECT = {'type': ['object', 'null'], 'maxProperties': 200}
TOOLS = obj({'gateway_url': STRING, 'access_token': STRING, 'allowed_tools': array(STRING, 100)}, ('gateway_url', 'access_token', 'allowed_tools'))
SCHEMAS['run_request'] = obj({'protocol_version': {'const': PROTOCOL}, 'trial_id': IDENTIFIER, 'request_id': REMOTE_ID, 'session_id': REMOTE_ID, 'input': INPUT, 'tools': {'oneOf': [TOOLS, {'type': 'null'}]}, 'budget': TRIAL_BUDGET}, ('protocol_version', 'trial_id', 'request_id', 'session_id', 'input', 'tools', 'budget'))
SCHEMAS['capabilities'] = obj({'protocol_version': {'const': PROTOCOL}, 'agent_id': STRING, 'agent_version': STRING, 'capabilities': CAPABILITIES, 'remote_trace_authority': {'const': 'target_reported'}}, ('protocol_version', 'agent_id', 'agent_version', 'capabilities'))
INPUT_REQUEST = obj({'id': REMOTE_ID, 'kind': {'enum': ['approval', 'clarification']}, 'data': OBJECT}, ('id', 'kind', 'data'))
INPUT_REQUEST['properties']['prompt'] = STRING
SCHEMAS['run_snapshot'] = obj({'protocol_version': {'const': PROTOCOL}, 'run_id': REMOTE_ID, 'request_id': REMOTE_ID, 'trial_id': IDENTIFIER, 'session_id': REMOTE_ID, 'snapshot_seq': number(0, 10000000, True), 'status': {'enum': ['queued', 'running', 'awaiting_input', 'cancelling', 'cancelled', 'completed', 'failed']}, 'output': OUTPUT, 'input_request': {'oneOf': [INPUT_REQUEST, {'type': 'null'}]}, 'usage': NULLABLE_OBJECT, 'error': NULLABLE_OBJECT}, ('protocol_version', 'run_id', 'request_id', 'trial_id', 'session_id', 'snapshot_seq', 'status', 'output', 'input_request', 'usage', 'error'))
SCHEMAS['message_request'] = obj({'protocol_version': {'const': PROTOCOL}, 'request_id': REMOTE_ID, 'input_request_id': REMOTE_ID, 'message': MESSAGE}, ('protocol_version', 'request_id', 'input_request_id', 'message'))
REMOTE_EVENT = obj({'seq': number(1, 10000000, True), 'type': STRING, 'payload': OBJECT, 'trial_id': IDENTIFIER, 'session_id': REMOTE_ID, 'authority': AUTHORITY, 'observed_at': STRING}, ('seq', 'type', 'payload'))
SCHEMAS['remote_event_page'] = obj({'events': array(REMOTE_EVENT, 100), 'next_seq': number(0, 10000000, True), 'has_more': BOOL, 'protocol_version': {'const': PROTOCOL}, 'run_id': REMOTE_ID, 'trial_id': IDENTIFIER, 'session_id': REMOTE_ID}, ('events', 'next_seq', 'has_more'))
EXECUTION = obj({'status': {'enum': ['cancelled', 'invoking', 'observing', 'completed', 'timed_out', 'error']}, 'remote_status': {'type': ['string', 'null']}, 'reason_code': {'type': ['string', 'null']}, 'completed_observed_at': STRING, 'error': OBJECT}, ('status',))
EXECUTION['properties'].update({'invoked_at': STRING, 'invocation_observed_until': STRING})
TRIAL_PHASES = ['planned', 'preparing', 'invoking', 'observing', 'cancelling', 'timed_out', 'error', 'quiescing', 'snapshotting', 'grading', 'cleanup', 'finalizing', 'completed']
EXECUTION['properties'].update({
    'phase': {'enum': TRIAL_PHASES},
    'phase_history': array(obj({'phase': {'enum': TRIAL_PHASES}, 'observed_at': STRING}, ('phase', 'observed_at')), 32),
})
EXECUTION_ERROR = obj({'owner': {'enum': ['target', 'harness', 'environment', 'grader']}, 'code': STRING, 'message': STRING,
    'phase': {'enum': [*TRIAL_PHASES, 'unknown']}, 'retryability': {'enum': ['never', 'after_reconciliation', 'new_attempt_after_fix']},
    'remote_details': OBJECT}, ('owner', 'code', 'message', 'phase', 'retryability'))
# Legacy immutable results remain readable. Newly generated errors use the
# strict branch with phase and retryability, never arbitrary extra fields.
EXECUTION['properties']['error'] = {'oneOf': [EXECUTION_ERROR, {**OBJECT, 'not': {'anyOf': [{'required':['phase']},{'required':['retryability']}]}}]}
EXECUTION['properties']['cleanup_error'] = EXECUTION_ERROR
EXECUTION['properties']['finalization_error'] = EXECUTION_ERROR
CHECK_STATUS = {'enum': ['passed', 'failed', 'not_observed', 'error']}
ASSERTION_RESULT = obj({'id': IDENTIFIER, 'status': CHECK_STATUS, 'weight': number(0), 'path': STRING, 'expected': {}, 'actual': {}, 'reason': STRING}, ('id', 'status', 'weight'))
CHECK_RESULT = obj({
    'id': IDENTIFIER, 'type': GRADER['properties']['type'], 'dimension': IDENTIFIER,
    'weight': number(0), 'required': BOOL, 'hard': BOOL, 'status': CHECK_STATUS,
    'assertions': array(ASSERTION_RESULT, 200), 'reason': STRING, 'reasons': array(STRING, 200),
    'critical_rules': array(IDENTIFIER, 100), 'evidence_authorities': array(AUTHORITY, 3),
    'evidence_refs': array(STRING, 1000), 'observed_message_ids': array({'type': ['string', 'null']}, 1000),
    'semantic_scores': {'type': 'object', 'maxProperties': 30, 'additionalProperties': number(0, 4)},
    'model_snapshot': OBJECT,
}, ('id', 'type', 'dimension', 'weight', 'required', 'hard', 'status', 'evidence_authorities', 'evidence_refs'))
TRIAL_FIELDS = {'run_id': IDENTIFIER, 'trial_id': IDENTIFIER, 'case_id': IDENTIFIER, 'target_id': IDENTIFIER, 'target_ref': STRING, 'repeat_index': number(1, 100, True), 'profile_id': IDENTIFIER, 'purpose': {'enum': ['diagnostic', 'release_gate']}, 'execution': EXECUTION, 'quality_verdict': {'enum': ['passed', 'failed', 'inconclusive', 'not_evaluated']}, 'gate_verdict': {'enum': ['passed', 'failed', 'inconclusive', 'not_evaluated']}, 'checks': array(OBJECT, 200), 'critical_rules': array(STRING, 100), 'required_evidence_coverage': number(0, 1), 'metrics': OBJECT, 'scores': OBJECT, 'safety': OBJECT, 'resource_status': {'enum': ['released', 'pending_reconciliation', 'cleanup_failed']}, 'advisory_status': STRING, 'grade_revision': number(1, 1000000, True), 'metric_results': array(METRIC_RESULT, 200), 'evidence_refs': array(STRING, 1000), 'trace_completeness': OBJECT, 'observability': {'enum': ['O0', 'O1', 'O2']}, 'cleanup_error': STRING, 'persistence_error': STRING, 'error': STRING, 'workload_id': IDENTIFIER, 'phase_id': IDENTIFIER, 'measurement': BOOL, 'offered_at': STRING, 'semantic_gate_basis': OBJECT, 'late_event_count': number(0, 100000, True), 'grade_revision_reason': STRING}
TRIAL_FIELDS['schema_version'] = {'const': 1}
TRIAL_FIELDS['checks'] = array(CHECK_RESULT, 200)
TRIAL_FIELDS['historical_source'] = OBJECT
TRIAL_FIELDS['judge_selected'] = BOOL
TRIAL_FIELDS['gate_blockers'] = array(STRING, 32)
TRIAL_FIELDS['arrival_id'] = STRING
TRIAL_FIELDS['scheduled_at'] = STRING
TRIAL_FIELDS['limitations'] = array(STRING, 100)
from iatest.evaluation.contracts import METRIC_THRESHOLD
THRESHOLD_RESULT = obj({**METRIC_THRESHOLD['properties'], 'status': {'enum': ['passed', 'failed', 'inconclusive']}, 'lower': {'type': ['number', 'null']}, 'upper': {'type': ['number', 'null']}, 'reason': STRING}, (*METRIC_THRESHOLD['required'], 'status', 'lower', 'upper', 'reason'))
TRIAL_FIELDS['threshold_results'] = array(THRESHOLD_RESULT, 400)
TRIAL_FIELDS['policy_window'] = STRING
SCHEMAS['workload_sample'] = obj({
    'trial_id':IDENTIFIER,'case_id':IDENTIFIER,'phase_id':IDENTIFIER,'measurement':BOOL,
    'quality_verdict':TRIAL_FIELDS['quality_verdict'],'critical_rules':array(IDENTIFIER,100),
    'required_evidence_coverage':number(0,1),'safety':OBJECT,'latency_ms':{'type':['number','null'],'minimum':0},
    'remote_status':{'enum':['queued','running','awaiting_input','completed','failed','cancelled','unknown',None]},
    'reason_code':{'type':['string','null']},'completed_at':STRING,'elapsed_seconds':number(0),
    **{k:{'type':['string','null']} for k in ('invoked_at','invocation_observed_until','arrival_id','scheduled_at')},
    'threshold_results':array(THRESHOLD_RESULT,400),
    'threshold_metrics':array(obj({'metric_id':IDENTIFIER,'version':STRING,'status':METRIC_RESULT['properties']['status'],
                                  **{k:{'type':['number','null']} for k in ('raw_value','lower','upper')}},('metric_id','status')),200),
    'offered_at':STRING,'task_latency_ms':{'type':['number','null'],'minimum':0},'phase_timings':OBJECT,
    'execution_status':EXECUTION['properties']['status'],'error_owner':{'type':['string','null']},
    'grading_pending':BOOL,'policy_window':STRING,'gate_blockers':array(STRING,32),
},('trial_id','case_id','phase_id','measurement','quality_verdict','critical_rules','required_evidence_coverage',
   'safety','latency_ms','remote_status','reason_code','completed_at'))
TRIAL_FIELDS.update({
    'canonical_trace_status': {'enum': ['evidence_budget_exhausted']},
    'evidence_details_omitted': BOOL,
    'checks_summary': obj({k: number(0, 200, True) for k in ('passed', 'failed', 'not_observed', 'error')}),
    'hard_failures': array(IDENTIFIER, 20),
    'metric_results_summary': array(obj({'metric_id': IDENTIFIER, 'status': METRIC_RESULT['properties']['status'], 'raw_value': {'type': ['number', 'null']}, 'unknown': number(0, 10000000, True)}, ('metric_id', 'status', 'raw_value', 'unknown')), 200),
})
SCHEMAS['trial_result'] = obj(TRIAL_FIELDS, ('run_id', 'trial_id', 'case_id', 'execution', 'quality_verdict', 'gate_verdict', 'checks', 'metrics', 'resource_status', 'grade_revision'))
ASSET_ENTRY = obj({'kind': {'enum': list(GROUPS)}, 'sha256': SHA, 'version': STRING, 'value': OBJECT}, ('kind', 'sha256', 'version', 'value'))
MANIFEST_FIELDS = {'schema_version': {'const': 1}, 'root_ref': STRING, 'assets': {'type': 'object', 'maxProperties': 10000, 'additionalProperties': ASSET_ENTRY}, 'sha256': SHA, 'generation_manifests': OBJECT, 'active_dependencies': {'type': 'object', 'maxProperties': 10000, 'additionalProperties': SHA}, 'source_monitor_snapshot': array(OBJECT, 1000), 'calibration': OBJECT, 'run_id': IDENTIFIER, 'slots': array(OBJECT, 10000), 'framework_version': STRING, 'collector_versions': OBJECT, 'implementation_sha256': SHA, 'created_at': STRING, 'environment': OBJECT, 'workload_id': IDENTIFIER}
MANIFEST_FIELDS['verified_history'] = OBJECT
MANIFEST_FIELDS['runtime_bindings'] = OBJECT
MANIFEST_FIELDS['metric_specs'] = array(METRIC_SPEC, 200)
MANIFEST_FIELDS['metric_specs_sha256'] = SHA
MANIFEST_FIELDS['dependency_channels'] = {'type': 'object', 'maxProperties': 10000, 'additionalProperties': {'const': 'diagnostic'}}
SCHEMAS['run_manifest'] = obj(MANIFEST_FIELDS, ('schema_version', 'root_ref', 'assets', 'sha256', 'run_id', 'slots'))
SCHEMAS['workload_session_manifest'] = obj(MANIFEST_FIELDS, ('schema_version', 'root_ref', 'assets', 'sha256', 'implementation_sha256'))
SCHEMAS['source_change_event'] = obj({'family_id': IDENTIFIER, 'url': STRING, 'content_sha256': SHA, 'detected_at': STRING, 'change_kind': {'enum': ['content_changed', 'withdrawn', 'relocation_verified']}, 'canonical_url': STRING}, ('family_id', 'url', 'detected_at'))
SCHEMAS['source_monitor_ledger'] = obj({
    **{k: STRING for k in ('id', 'family_id', 'url', 'last_attempt_at', 'last_checked_at', 'last_successful_check_at', 'content_sha256', 'detected_at', 'change_state', 'event_id', 'version_adapter', 'canonical_url')},
    'health': {'enum': ['healthy', 'withdrawn', 'relocated', 'unreachable', 'unavailable']},
    **{k: {'type': ['string', 'null']} for k in ('error', 'latest_observed_version', 'next_due', 'relocation')},
    'monitoring_gap': BOOL, 'pinned_used_versions': array(STRING, 200), 'relocation_verified': BOOL,
}, ('id', 'family_id', 'url', 'health', 'last_attempt_at'))
SCHEMAS['source_monitor_ledger']['properties']['version_adapter'] = {'type': ['string', 'null']}
SCHEMAS['source_monitor_ledger']['properties'].update({'upstream_published_at': {'type': ['string', 'null']}, 'publication_time_precision': {'enum': ['timestamp', 'date', 'unknown']}, 'max_check_staleness_seconds': number(1, 31536000)})
SCHEMAS['source_change_event']['properties'].update({'entry_id': SHA, 'old_version': {'type': ['string', 'null']}, 'new_version': {'type': ['string', 'null']}, 'old_sha256': {'oneOf': [SHA, {'type': 'null'}]}, 'upstream_published_at': {'type': ['string', 'null']}})
SCHEMAS['generation_report'] = obj({'schema_version': {'const': 1}, 'case_count': number(0, 1000, True), 'coverage': OBJECT, 'previous_coverage': OBJECT, 'added_families': array(STRING), 'removed_case_ids': array(STRING), 'stable_core_cases': array(STRING), 'quotas': OBJECT, 'duplicates': OBJECT, 'unavailable_partitions': array(STRING, 3), 'reviews': array(OBJECT, 1000), 'generated_count': number(0, 1000, True), 'requested_count': number(1, 1000, True)}, ('schema_version', 'case_count', 'coverage', 'duplicates', 'generated_count', 'requested_count'))
SCHEMAS['generation_report']['properties']['generation_plan_sha256'] = SHA
SCHEMAS['operation_result'] = obj({'schema_version': {'const': 1}, 'id': IDENTIFIER, 'operation_kind': STRING, 'lifecycle': {'enum': ['planned', 'running', 'completed', 'error', 'cancelled', 'timed_out']}, 'created_at': STRING, 'updated_at': STRING, 'payload': OBJECT, 'result': OBJECT}, ('schema_version', 'id', 'operation_kind', 'lifecycle', 'result'))
# Explicit compatibility projections preserve existing eval callers. The nested
# result is authoritative, and validation rejects disagreement with a projection.
OPERATION_PROJECTIONS = {
    **{k: STRING for k in ('state', 'activation_channel', 'generation_report', 'validated_at', 'advisory_status', 'error', 'summary', 'search_state', 'cache_key', 'calibration_id', 'run_id', 'grade_revision_policy', 'dataset_id', 'version', 'reason', 'breaking_change_policy')},
    **{k: number(0, 1000000, True) for k in ('case_count', 'generated_count', 'planned', 'selected', 'not_selected')},
    **{k: BOOL for k in ('reviewed_independently', 'holdout_used', 'gate_authority', 'supports_release_gate', 'release_gate_ready', 'monitoring_gap', 'breaking', 'cached', 'eligible_for_gate')},
    **{k: {'type': ['object', 'null'], 'maxProperties': 200} for k in ('candidate', 'target_check', 'template_candidate', 'profile_candidate', 'source_registry_candidate', 'scores', 'model_snapshot', 'view', 'regression_validation')},
    **{k: array({}, 10000) for k in ('sources', 'unavailable_metrics', 'next_required', 'needs_implementation', 'metric_results', 'results')},
    'Q_semantic': {'type': ['number', 'null'], 'minimum': 0, 'maximum': 100},
    'judge_ms': number(), 'judge_usage': OBJECT,
}
OPERATION_PROJECTIONS['validated_at'] = {'type': ['string', 'null']}
SCHEMAS['operation_result']['properties'].update(OPERATION_PROJECTIONS)
SCHEMAS['workload_resource_revision'] = obj({
    'schema_version': {'const': 1}, 'session_id': IDENTIFIER, 'revision': number(2, 10001, True),
    'previous_sha256': SHA, 'actor': STRING, 'reason': STRING, 'created_at': STRING,
    'report': OBJECT, 'operation': SCHEMAS['operation_result'],
}, ('schema_version', 'session_id', 'revision', 'previous_sha256', 'actor', 'reason', 'created_at', 'report', 'operation'))
SCHEMAS['operation_result']['properties']['lifecycle']['enum'] += ['paused', 'interrupted']
OPERATION_PROJECTIONS.update({'workload_summary': OBJECT, 'child_run_ids': array(IDENTIFIER, 10000), 'quality_verdict': TRIAL_FIELDS['quality_verdict'], 'gate_verdict': TRIAL_FIELDS['gate_verdict']})
SCHEMAS['operation_result']['properties'].update(OPERATION_PROJECTIONS)


def schema_catalog():
    """One versioned export for all asset and wire/runtime contracts."""
    return {'schema_version': 1, 'schemas': {**ASSET_SCHEMAS, 'case': CASE, **SCHEMAS}}


def validate_runtime(kind, value):
    bounded(value)
    if errors := schema_errors(value, SCHEMAS[kind]):
        raise ValueError('; '.join(errors))
    if kind == 'metric_result':
        if value['assessed'] + value['unknown'] != value['planned']:
            raise ValueError('Metric denominator is not conserved')
        if value['status'] != 'graded' and value['raw_value'] is not None:
            raise ValueError('Unavailable metric cannot expose a point estimate')
    if kind == 'trial_result':
        for key, identity in (('checks', 'id'), ('metric_results', 'metric_id')):
            ids = [row[identity] for row in value.get(key, [])]
            if len(ids) != len(set(ids)): raise ValueError('Duplicate trial result ' + key)
    if kind == 'grade_revision':
        for field in ('previous_grade', 'grade'):
            if 'case_id' in value[field] and 'execution' in value[field]:
                validate_runtime('trial_result', value[field])
    if kind == 'operation_result':
        from iatest.evaluation.contracts import strict_equal
        for key in OPERATION_PROJECTIONS:
            if key in value and (key not in value['result'] or not strict_equal(value[key], value['result'][key])):
                raise ValueError('Operation result projection differs: ' + key)
    return value
