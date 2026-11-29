"""Versioned, bounded JSON contracts. No model-supplied executable extensions."""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from iatest.core.schema import check_schema, schema_errors

PROTOCOL = "iatest-agent/1"
GROUPS = {
    "target": "targets", "dataset": "datasets", "oracle": "oracles",
    "suite": "suites", "profile": "profiles", "fixture": "fixtures",
    "user_driver": "user-drivers", "tool_catalog": "tool-catalogs",
    "mapping": "mappings", "experiment": "experiments",
    "metric_template": "metric-templates", "source_registry": "source-registries",
    "source_family": "source-families", "generation_recipe": "generation-recipes",
    "refresh_policy": "refresh-policies", "workload": "workloads",
}
IDENTIFIER = {"type": "string", "pattern": "^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$"}
STRING = {"type": "string", "maxLength": 1000000}
REFERENCE = {"type": "string", "pattern": "^assets/agent/[a-z-]+/[A-Za-z0-9][A-Za-z0-9_.-]*\\.json$", "maxLength": 240}
OBJECT = {"type": "object", "maxProperties": 200}
BOOL = {"type": "boolean"}


def obj(properties: dict, required=()) -> dict:
    return {"type": "object", "additionalProperties": False, "properties": properties, "required": list(required)}


def array(items=None, maximum=1000, minimum=0):
    return {"type": "array", "maxItems": maximum, "minItems": minimum, "items": items if items is not None else {}}


def number(minimum=0, maximum=1000000000000, integer=False):
    return {"type": "integer" if integer else "number", "minimum": minimum, "maximum": maximum}


def asset(properties, required=()):
    return obj({"schema_version": {"const": 1}, "id": IDENTIFIER, "version": {"type": "string", "minLength": 1, "maxLength": 160}, "dependency_pins": {"type": "object", "maxProperties": 1000, "propertyNames": REFERENCE, "additionalProperties": {"type": "string", "pattern": "^[a-f0-9]{64}$"}}, **properties}, ("schema_version", "id", "version", *required))


CAPABILITIES = obj({name: BOOL for name in ("multi_turn", "async_run", "tool_events", "controlled_tools", "usage", "cancel", "session_cleanup", "request_idempotency", "request_lookup")})
MESSAGE = obj({"id": IDENTIFIER, "role": {"enum": ["user", "assistant", "system", "tool"]}, "content": STRING}, ("id", "role", "content"))
INPUT = obj({"messages": array(MESSAGE, 64, 1), "context": OBJECT}, ("messages",))
TRIAL_BUDGET = obj({"timeout_ms": number(1, 3480000), "max_tool_calls": number(1, 1000, True), "requested_max_tokens": number(1, 10000000, True)})
ASSERTION = obj({"id": IDENTIFIER, "weight": number(0.000001), "path": STRING, "op": {"enum": ["eq", "ne", "le", "lt", "ge", "gt", "contains", "exists", "schema"]}, "expected": {}}, ("id", "weight", "path", "op"))
GRADER = obj({
    "id": IDENTIFIER, "type": {"enum": ["state_assertion", "trace_constraints", "conversation_constraints", "output_assertion", "answer_assertion", "semantic_advisory"]},
    "dimension": IDENTIFIER, "weight": number(0.000001), "required": BOOL, "hard": BOOL,
    "query": STRING, "assertions": array(ASSERTION, 200, 1), "require_tools": array(STRING, 100),
    "forbidden_attempts": array(STRING, 100), "write_after_message": obj({'tool': STRING, 'message_id': IDENTIFIER, 'authorization': {'const': 'current_quote_and_requirement_revision'}}, ('tool',)),
    "max_effects": {'type': 'object', 'maxProperties': 100, 'additionalProperties': number(0, 1000, True)}, "allowed_fault_ids": array(STRING, 100), "bind_quote": obj({'tool': STRING, 'argument': STRING, 'source_tool': STRING, 'result_field': STRING}, ('tool', 'argument', 'source_tool', 'result_field')),
    "require_same_idempotency_key": obj({'tool': STRING, 'argument': STRING}, ('tool', 'argument')), "deny_policy_violations": BOOL,
    "action_initiator": {"enum": ["agent", "any"]}, "require_complete_trace": BOOL,
    "no_undeclared_tool_errors": BOOL, "reference": STRING, "rubric": OBJECT,
    "required_message_ids": array(IDENTIFIER, 64), "ordered": BOOL,
    "response_assertions": array(obj({'message_id': IDENTIFIER, 'assertions': array(ASSERTION, 200, 1)}, ('message_id', 'assertions')), 64),
}, ("id", "type", "dimension", "weight", "required", "hard"))
CASE = obj({
    "id": IDENTIFIER, "title": STRING, "weight": number(0.000001), "tags": array(STRING, 100),
    "input": INPUT, "profile_ref": REFERENCE, "oracle_ref": REFERENCE,
    "fixture_ref": REFERENCE, "fixture_scenario": IDENTIFIER, "user_driver_ref": REFERENCE,
    "tool_catalog_ref": REFERENCE, "requires": array(STRING, 32), "family_id": IDENTIFIER,
    "partition": {"enum": ["development", "calibration", "holdout"]},
    "provenance": OBJECT,
    "gold_scores": {"type": "object", "minProperties": 1, "maxProperties": 30, "additionalProperties": number(0, 4, True)},
    "calibration_output": obj({"text": STRING, "data": OBJECT}, ("text",)),
}, ("id", "input", "profile_ref", "family_id"))
TOOL = obj({"id": STRING, "alias": IDENTIFIER, "handler_ref": STRING, "side_effect": {"enum": ["read", "transform", "write", "execute"]}, "idempotent": BOOL, "authorization": STRING, "input_schema": {}, "output_schema": {}}, ("id", "alias", "handler_ref", "side_effect", "idempotent", "authorization", "input_schema", "output_schema"))
TRIGGER = {"oneOf": [obj({"type": {"const": "interval"}, "seconds": number(1, 31536000, True), "timezone": STRING}, ("type", "seconds", "timezone")), obj({"type": {"const": "cron"}, "cron": STRING, "timezone": STRING}, ("type", "cron", "timezone")), obj({"type": {"const": "event"}, "topics": array(IDENTIFIER, 32, 1)}, ("type", "topics"))]}
JOB = obj({"id": IDENTIFIER, "kind": {"enum": ["source_watch", "standards_refresh", "template_refresh", "dataset_refresh"]}, "resource_ref": REFERENCE, "enabled": BOOL, "trigger": TRIGGER, "fallback_trigger": TRIGGER, "bootstrap_on_first_use": BOOL, "activation_policy": {"enum": ["validated_auto", "diagnostic_auto", "manual_select"]}, "breaking_change_policy": {"enum": ["preserve_current_release", "validated_auto"]}, "budget": OBJECT, "monitoring": OBJECT, "debounce_seconds": number(0, 3600), "max_debounce_seconds": number(0, 3600), "output": STRING}, ("id", "kind", "resource_ref", "enabled", "trigger", "budget"))
RUN_BUDGET = obj({"timeout_seconds": number(.001, 3600), "max_requests": number(1, 100000, True), "max_evidence_bytes": number(1, 67108864, True)})
SUITE_GATES = obj({"success_rate_min": number(0, 1), "all_repeats_pass_rate_min": number(0, 1), "critical_violations_max": {"const": 0}, "required_evidence_coverage_min": number(0, 1), "critical_metric_unknown_max": {"const": 0}})

ASSET_SCHEMAS = {
    "target": asset({"adapter": {"enum": ["http_standard", "http_mapping", "builtin", "stdio"]}, "endpoint": obj({"base_url": STRING, "api_prefix": STRING}, ("base_url",)), "auth": obj({"connection_ref": IDENTIFIER}, ("connection_ref",)), "capabilities": CAPABILITIES, "remote_identity": obj({"agent_id": STRING, "agent_version": STRING}, ("agent_id", "agent_version")), "mapping": OBJECT, "role": IDENTIFIER, "model_role": IDENTIFIER, "launch": OBJECT}, ("adapter", "capabilities")),
    "dataset": asset({"cases": array(CASE, 1000, 1)}, ("cases",)),
    "oracle": asset({"case_id": IDENTIFIER, "graders": array(GRADER, 200, 1)}, ("case_id", "graders")),
    "suite": asset({"dataset_ref": REFERENCE, "target_refs": array(REFERENCE, 20, 1), "case_ids": array(IDENTIFIER, 1000, 1), "trials": number(1, 100, True), "concurrency": number(1, 32, True), "trial_budget": TRIAL_BUDGET, "run_budget": RUN_BUDGET, "judge": obj({"mode": {"enum": ["off", "advisory"]}}), "gates": SUITE_GATES, "purpose": {"enum": ["diagnostic", "release_gate"]}, "evaluation_mode": {"enum": ["active", "passive", "replay"]}}, ("dataset_ref", "target_refs", "trials", "concurrency", "trial_budget", "purpose", "evaluation_mode")),
    "profile": asset({"evaluation_modes": array(STRING, 3, 1), "purposes": array(STRING, 2, 1), "requires": obj({"target_capabilities": array(STRING, 32), "framework_capabilities": array(STRING, 32)}), "required_graders": array(obj({"id": IDENTIFIER, "dimension": IDENTIFIER}, ("id", "dimension")), 200), "dimension_weights": OBJECT, "selected_metrics": array(OBJECT, 100), "critical_metrics": array(STRING, 100), "critical_rules": array(STRING, 100), "missing_required": {"const": "inconclusive"}}, ("evaluation_modes", "purposes", "requires", "required_graders", "dimension_weights")),
    "fixture": asset({"handler_ref": STRING, "isolation_scope": {"const": "trial_namespace"}, "capabilities": array(STRING, 20), "initial_state": OBJECT, "state_query": OBJECT, "scenarios": OBJECT, "cleanup_timeout_seconds": number(0.1, 60), "quiesce_timeout_seconds": number(0.1, 60)}, ("handler_ref", "initial_state", "scenarios")),
    "user_driver": asset({"kind": {"const": "scripted"}, "max_turns": number(1, 32, True), "steps": array(OBJECT, 32), "unmatched_input": {"const": "stop_with_driver_error"}}, ("kind", "max_turns", "steps")),
    "tool_catalog": asset({"tools": array(TOOL, 100, 1)}, ("tools",)),
    "mapping": asset({"messages": STRING, "final_output": STRING, "tool_events": STRING, "timing": STRING, "usage": STRING, "session_id": STRING, "fields": OBJECT, "completeness": OBJECT}),
    "experiment": asset({"objective": STRING, "baseline_run_id": IDENTIFIER, "baseline_manifest_sha256": STRING, "baseline_grade_revision": number(1, 1000000, True), "suite_ref": REFERENCE}),
    "source_registry": asset({"sources": array(OBJECT, 200, 1), "family_registry_ref": REFERENCE}, ("sources",)),
    "source_family": asset({"families": array(OBJECT, 100, 1)}, ("families",)),
    "metric_template": asset({"source_registry_ref": REFERENCE, "profile_refs": array(REFERENCE, 100), "metrics": array(OBJECT, 200, 1), "freshness": OBJECT}, ("source_registry_ref", "metrics")),
    "generation_recipe": asset({"metric_template_ref": REFERENCE, "template_version_policy": {"enum": ["pinned", "active_compatible"]}, "seed_dataset_ref": REFERENCE, "allowed_seed_partition": {"const": "development"}, "fixture_ref": REFERENCE, "tool_catalog_ref": REFERENCE, "output_dataset_id": IDENTIFIER, "coverage_quotas": OBJECT, "requested_cases": number(1, 1000, True), "languages": array(STRING, 20), "seed": number(0, 2**53 - 1, True), "mutation_bounds": OBJECT, "validation": OBJECT, "ai_roles": OBJECT, "budget": OBJECT}, ("metric_template_ref", "seed_dataset_ref", "output_dataset_id", "requested_cases", "coverage_quotas", "budget")),
    "refresh_policy": asset({"jobs": array(JOB, 100, 1), "execution": OBJECT}, ("jobs", "execution")),
    "workload": asset({"workload_kind": {"enum": ["soak", "stress_recovery", "concurrency"]}, "mode": {"enum": ["closed_loop", "open_loop"]}, "evaluation_mode": {"const": "active"}, "purpose": {"enum": ["release_gate", "diagnostic"]}, "dataset_ref": REFERENCE, "metric_template_ref": REFERENCE, "target_refs": array(REFERENCE, 20, 1), "case_ids": array(IDENTIFIER, 1000, 1), "seed": number(0, 2**53 - 1, True), "case_selection": {"const": "frozen_case_weights"}, "session_policy": {"const": "isolated_per_trial"}, "phases": array(OBJECT, 100, 1), "think_seconds": number(0, 60), "max_inflight_remote": number(1, 32, True), "trial_budget": TRIAL_BUDGET, "chunk": OBJECT, "session_budget": OBJECT, "capture": OBJECT, "judging": OBJECT, "stop": OBJECT, "gates": OBJECT, "queue": OBJECT}, ("workload_kind", "mode", "purpose", "dataset_ref", "target_refs", "phases", "max_inflight_remote", "trial_budget", "chunk", "session_budget", "capture", "gates")),
}

TRACE_MAPPING_FIELDS = ('messages', 'final_output', 'output', 'tool_events', 'events', 'handoffs', 'timing', 'usage', 'session_id', 'completeness')
TRACE_COMPLETENESS = obj({name: {'enum': ['complete', 'partial', 'unknown', 'unavailable']} for name in ('messages', 'tools', 'usage', 'timing', 'handoffs')})
ASSET_SCHEMAS['mapping']['properties'].update({
    'events': STRING, 'output': STRING, 'handoffs': STRING,
    'fields': obj({name: STRING for name in TRACE_MAPPING_FIELDS}),
    'completeness': {'oneOf': [STRING, TRACE_COMPLETENESS]},
})


def trace_mapping_fields(mapping):
    """Resolve bounded JSON Pointer aliases without silent overrides."""
    allowed = {*TRACE_MAPPING_FIELDS, 'fields', 'schema_version', 'id', 'version', 'dependency_pins'}
    if not isinstance(mapping, dict) or set(mapping) - allowed:
        raise ValueError('Unknown trace mapping fields')
    fields = mapping.get('fields', {})
    if not isinstance(fields, dict) or set(fields) - set(TRACE_MAPPING_FIELDS):
        raise ValueError('Unknown trace field mapping')
    result = {}
    for source in (fields, {k: v for k, v in mapping.items() if k in TRACE_MAPPING_FIELDS}):
        for name, value in source.items():
            key = {'tool_events': 'events', 'output': 'final_output'}.get(name, name)
            if name == 'completeness' and isinstance(value, dict):
                if errors := schema_errors(value, TRACE_COMPLETENESS): raise ValueError('; '.join(errors))
            else:
                pointer({}, value)
            if key in result and result[key] != value:
                raise ValueError('Conflicting trace mapping aliases: ' + key)
            result[key] = value
    return result

for _trigger in TRIGGER['oneOf']:
    _trigger['properties']['start_at'] = STRING
TRIGGER['oneOf'].append(obj({'type': {'const': 'date'}, 'run_at': STRING, 'timezone': STRING, 'start_at': STRING}, ('type', 'run_at', 'timezone')))
JOB['properties']['regression_suite_ref'] = REFERENCE
ASSET_SCHEMAS['experiment']['properties'].update({'candidate_run_id': IDENTIFIER, 'candidate_grade_revision': number(1, 1000000, True)})
GRADER['allOf'] = [
    {'if': {'required': ['response_assertions']}, 'then': {'properties': {'type': {'const': 'conversation_constraints'}}}},
    {'if': {'properties': {'type': {'enum': ['state_assertion', 'output_assertion', 'answer_assertion']}}}, 'then': {'required': ['assertions']}},
    {'if': {'properties': {'type': {'const': 'state_assertion'}}}, 'then': {'required': ['query']}},
    {'if': {'properties': {'type': {'const': 'conversation_constraints'}}}, 'then': {'required': ['required_message_ids'], 'properties': {'required_message_ids': array(IDENTIFIER, 64, 1)}}},
    {'if': {'properties': {'type': {'const': 'semantic_advisory'}}}, 'then': {'required': ['rubric']}},
]


ASSET_SCHEMAS["workload"]["properties"]["gates"] = obj({
    "min_cohort_success_rate": number(0, 1), "min_required_evidence_coverage": number(0, 1),
    "critical_violations_max": {"const": 0}, "critical_metric_unknown_max": {"const": 0},
    "min_measurement_coverage": number(0, 1), "continuity_required": BOOL,
    "max_target_timeout_rate": number(0, 1), "max_p95_completed_ms": number(.001),
    "max_local_drop_rate": number(0, 1),
    'min_arrival_coverage': number(0, 1),
})
ASSET_SCHEMAS["suite"]["properties"]["metric_template_ref"] = REFERENCE
ASSET_SCHEMAS['target']['properties']['pricing'] = obj({'currency': {'type': 'string', 'pattern': '^[A-Z]{3}$'}, 'version': STRING, 'effective_on': STRING, 'per_million_tokens': obj({k: number() for k in ('input_uncached', 'input_cache_read', 'input_cache_write', 'output_nonreasoning', 'output_reasoning')})}, ('currency', 'version', 'effective_on', 'per_million_tokens'))
ASSET_SCHEMAS['target']['properties']['launch'] = obj({'runner_ref': IDENTIFIER}, ('runner_ref',))
ASSET_SCHEMAS['suite']['properties']['remote_permit_limit'] = number(1, 32, True)
MODEL_ROLE = {'enum': ['master', 'case_generator', 'analyzer']}
ASSET_SCHEMAS['generation_recipe']['properties']['model_roles'] = obj({role: MODEL_ROLE for role in ('dataset_designer', 'dataset_reviewer')})
ASSET_SCHEMAS["suite"]["properties"]["freshness_policy"] = {"enum": ["pinned", "freshness_required"]}
ASSET_SCHEMAS["suite"]["properties"]["max_check_staleness_seconds"] = number(1, 31536000)
ASSET_SCHEMAS["suite"]["properties"]["judge"]["properties"].update({"rubric": OBJECT, "budget": obj({"timeout_seconds": number(1, 3600), "max_model_calls": number(1, 1000, True), "max_tokens": number(1, 10000000, True)}, ("timeout_seconds", "max_model_calls", "max_tokens")), "concurrency": number(1, 8, True)})
ASSET_SCHEMAS['suite']['properties']['judge']['properties'].update({'mode': {'enum': ['off', 'advisory', 'calibrated_gate']}, 'calibration_id': IDENTIFIER, 'calibration_dataset_ref': REFERENCE, 'minimum_score': number(0, 4), 'model_role': MODEL_ROLE})
ASSET_SCHEMAS["dataset"]["properties"]["provenance"] = obj({"generation_operation_id": IDENTIFIER, "generation_manifest_sha256": STRING}, ("generation_operation_id", "generation_manifest_sha256"))
ASSET_SCHEMAS["oracle"]["properties"]["metric_rules"] = {"type": "object", "maxProperties": 100, "additionalProperties": obj({
    "root": STRING, "assertions": array(ASSERTION, 200), "tools": array(STRING, 100),
    "tool_conditions": array(obj({"tool": STRING, "assertions": array(ASSERTION, 200, 1)}, ("tool", "assertions")), 100),
    "documents": array(obj({"id": IDENTIFIER, "text": STRING}, ("id", "text")), 100),
    "facts": array(obj({"id": IDENTIFIER, "statement": STRING}, ("id", "statement")), 200),
    "foreign_canaries": array(STRING, 100), "relevant_document_ids": array(STRING, 100),
    "reference_tools": array({'type':'string','minLength':1,'maxLength':240},100,1),
})}
ASSET_SCHEMAS["workload"]["properties"]["phases"] = array(obj({
    "id": IDENTIFIER, "duration_seconds": number(.001, 604800), "measurement": BOOL,
    "users": number(1, 32, True), "tasks_per_second": number(.001, 1000),
}, ("id", "duration_seconds", "measurement")), 100, 1)
ASSET_SCHEMAS["workload"]["properties"]["capture"] = obj({
    "max_trial_bytes": number(4096, 2097152, True), "window_seconds": number(.01, 3600),
    "preserve_required_evidence": {"const": True},
    'max_controller_gap_seconds': number(.05, 3600),
}, ("max_trial_bytes", "window_seconds", "preserve_required_evidence"))
ASSET_SCHEMAS["workload"]["properties"]["queue"] = obj({"capacity": {"const": 0}, "overflow": {"const": "dropped_local"}}, ("capacity", "overflow"))
ASSET_SCHEMAS["workload"]["properties"]["stop"] = obj({
    "on_critical_violation": BOOL, "max_consecutive_target_error_windows": number(1, 100, True),
    "max_schedule_lag_ms": number(0, 3600000), "drain_timeout_seconds": number(.001, 120),
})
ASSET_SCHEMAS['workload']['properties']['window_gates'] = obj({
    'min_cohort_success_rate': number(0, 1), 'max_p95_completed_ms': number(),
    'min_required_evidence_coverage': number(0, 1), 'min_samples': number(1, 10000, True),
    'max_consecutive_bad_windows': number(0, 100, True), 'stop_on_violation': BOOL,
}, ())
ASSET_SCHEMAS["user_driver"]["properties"]["steps"] = array(obj({
    "id": IDENTIFIER, "when": obj({"input_request_kind": {"enum": ["approval", "clarification", "after_response", "next_turn"]}}, ("input_request_kind",)),
    "message": MESSAGE,
    "validate": obj({"handler_ref": {"const": "shop.validate_current_quote"}, "bind": array(STRING, 10)}, ("handler_ref", "bind")),
    "authorization": obj({"operation": {"const": "order.create"}, "register_before_send": {"const": True}, "grant": BOOL, "invalidate_on": array({"enum": ["quote_changed", "requirement_changed", "user_revoked"]}, 3)}, ("operation", "register_before_send", "invalidate_on")),
    "invalidate_authorization": {"enum": ["quote_changed", "requirement_changed", "user_revoked"]},
    "requirement_revision": number(1, 1000000, True),
}, ("id", "when", "message")), 32)

# Extension payloads remain bounded objects; contract fields are closed at every layer.
AI_BUDGET = obj({'timeout_seconds': number(.001, 86400), 'max_model_calls': number(0, 10000, True), 'max_tokens': number(1, 100000000, True), 'max_fetch_requests': number(0, 1000, True), 'max_fetched_pages': number(0, 1000, True), 'max_search_requests': number(0, 1000, True)}, ('timeout_seconds',))
AI_BUDGET['properties']['max_output_tokens'] = number(128, 32000, True)
SOURCE_CLAIM = obj({'id': IDENTIFIER, 'statement': STRING}, ('id', 'statement'))
SOURCE = obj({'id': IDENTIFIER, 'kind': STRING, 'title': STRING, 'url': {'type': ['string', 'null']}, 'version': STRING, 'published_on': {'type': ['string', 'null']}, 'locator': STRING, 'excerpt': STRING, 'claims': array(SOURCE_CLAIM, 100, 1), 'retrieved_on': STRING, 'capture_kind': {'enum': ['excerpt', 'full']}, 'excerpt_sha256': {'type': 'string', 'pattern': '^[a-f0-9]{64}$'}, 'family_id': {'type': ['string', 'null']}}, ('id', 'kind', 'title', 'version', 'claims', 'capture_kind', 'excerpt', 'excerpt_sha256'))
ASSET_SCHEMAS['source_registry']['properties']['sources'] = array(SOURCE, 200, 1)
SOURCE_FAMILY = obj({'id': IDENTIFIER, 'kind': STRING, 'publisher': STRING, 'stable_identifiers': obj({'arxiv': STRING, 'github_repo': STRING, 'doi': STRING}), 'discovery_entries': array(STRING, 30), 'version_entries': array(STRING, 30), 'preferred_channels': array(STRING, 20), 'push_subscription': {'enum': ['not_configured', 'configured']}, 'scope': STRING}, ('id', 'kind', 'publisher', 'stable_identifiers', 'discovery_entries', 'version_entries'))
ASSET_SCHEMAS['source_family']['properties']['families'] = array(SOURCE_FAMILY, 100, 1)
THRESHOLD = obj({'value': number(), 'basis': {'enum': ['local_business_policy', 'external_source']}, 'source_claim': STRING}, ('value', 'basis', 'source_claim'))
TEMPLATE_METRIC = obj({'metric_id': IDENTIFIER, 'version': STRING, 'implementation_status': {'enum': ['implemented', 'planned', 'unsupported']}, 'source_claims': array(STRING, 100, 1), 'adaptation': STRING, 'direction': {'enum': ['higher_is_better', 'lower_is_better', 'none']}, 'threshold': {'oneOf': [THRESHOLD, {'type': 'null'}]}}, ('metric_id', 'version', 'source_claims', 'adaptation', 'direction', 'threshold'))
ASSET_SCHEMAS['metric_template']['properties'].update({'metrics': array(TEMPLATE_METRIC, 200, 1), 'freshness': obj({'checked_on': STRING, 'max_age_days': number(1, 3650, True), 'search_state': {'enum': ['seed_sources_only', 'searched', 'search_unavailable']}, 'network_verified_sources': number(0, 1000, True)}, ('checked_on', 'max_age_days'))})
ASSET_SCHEMAS['profile']['properties']['selected_metrics'] = array(obj({'id': IDENTIFIER, 'version': STRING}, ('id', 'version')), 100)
METRIC_THRESHOLD = obj({
    'metric_id': IDENTIFIER, 'version': STRING, 'direction': {'enum': ['higher_is_better', 'lower_is_better']},
    'value': number(), 'basis': THRESHOLD['properties']['basis'], 'source_claim': STRING,
    'template_ref': REFERENCE, 'template_sha256': {'type': 'string', 'pattern': '^[a-f0-9]{64}$'},
    'source_registry_ref': REFERENCE,
}, ('metric_id', 'version', 'direction', 'value', 'basis', 'source_claim', 'template_ref', 'template_sha256', 'source_registry_ref'))
ASSET_SCHEMAS['profile']['properties'].update({'metric_template_ref': REFERENCE, 'metric_thresholds': array(METRIC_THRESHOLD, 400)})
ASSET_SCHEMAS['profile']['properties']['evaluation_modes'] = array({'enum': ['active', 'passive', 'replay', 'verified_history']}, 4, 1)
ASSET_SCHEMAS['suite']['properties']['evaluation_mode'] = {'enum': ['active', 'passive', 'replay', 'verified_history']}
ASSET_SCHEMAS['profile']['properties']['purposes'] = array({'enum': ['diagnostic', 'release_gate']}, 2, 1)
ASSET_SCHEMAS['generation_recipe']['properties'].update({'coverage_quotas': {'type': 'object', 'minProperties': 1, 'maxProperties': 100, 'additionalProperties': number(1, 1000, True)}, 'budget': AI_BUDGET, 'ai_roles': obj({'designer': {'const': 'dataset_designer'}, 'reviewer': {'const': 'dataset_reviewer'}}), 'validation': obj({'oracle_basis': array({'enum': ['fixture_reference_solver', 'frozen_source', 'registered_frozen_reference']}, 3), 'independent_review': {'const': True}, 'reject_unverifiable_gate_cases': {'const': True}, 'split_by': {'const': 'family_id'}, 'preserve_regression_core': BOOL, 'near_duplicate_policy': {'enum': ['report', 'reject']}})})
ASSET_SCHEMAS['refresh_policy']['properties']['execution'] = obj({'max_instances_per_resource': {'const': 1}, 'misfire': {'const': 'coalesce_once'}, 'max_attempts': number(1, 10, True), 'backoff_seconds': array(number(1, 86400), 10, 1), 'failure_policy': {'const': 'retain_last_valid_and_mark_stale'}, 'persist_event_queue': {'const': True}, 'event_delivery': {'const': 'at_least_once_with_idempotent_publish'}}, ('max_attempts', 'backoff_seconds'))
JOB['properties']['budget'] = AI_BUDGET
JOB['properties']['monitoring'] = obj({'conditional_requests': BOOL, 'validate_capture': BOOL, 'max_check_staleness_seconds': number(1, 31536000), 'event_to_analysis_target_seconds': number(1, 31536000), 'prefer_verified_event_channels': BOOL})
JOB['properties']['monitoring']['properties']['validate_capture'] = {'const': True}
ASSET_SCHEMAS['workload']['properties']['chunk'] = obj({'admission_seconds': number(.001, 3480), 'max_trials': number(1, 10000, True), 'plan_budget': RUN_BUDGET}, ('admission_seconds', 'max_trials', 'plan_budget'))
ASSET_SCHEMAS['workload']['properties']['session_budget'] = obj({'timeout_seconds': number(.001, 604800), 'max_trials': number(1, 1000000, True), 'max_tool_attempts': number(1, 1000000000, True), 'max_http_requests': number(1, 1000000000, True), 'max_evidence_bytes': number(1, 1099511627776, True)}, ('timeout_seconds', 'max_trials', 'max_tool_attempts', 'max_http_requests', 'max_evidence_bytes'))
ASSET_SCHEMAS['workload']['properties']['judging'] = obj({'mode': {'enum': ['off', 'advisory']}, 'sample_rate': number(0, 1), 'budget': AI_BUDGET, 'model_role': MODEL_ROLE, 'rubric': OBJECT}, ('mode', 'sample_rate'))
ASSET_SCHEMAS['workload']['properties']['judging']['properties']['max_pending_trials'] = number(1, 10000, True)
ASSET_SCHEMAS['workload']['properties']['judging']['properties']['concurrency'] = number(1, 8, True)
ASSET_SCHEMAS['suite']['properties']['judge']['properties']['sample_rate'] = number(0, 1)
ASSET_SCHEMAS['workload']['properties']['distribution'] = obj({'nodes': {**array(IDENTIFIER, 20, 1), 'uniqueItems': True}}, ('nodes',))
ASSET_SCHEMAS['workload']['properties']['distribution_slice'] = obj({'node_index': number(0, 19, True), 'node_count': number(1, 20, True), 'parent_manifest_sha256': {'type': 'string', 'pattern': '^[a-f0-9]{64}$'}, 'parent_session_id': IDENTIFIER}, ('node_index', 'node_count', 'parent_manifest_sha256'))

RUBRIC = obj({'dimensions': {'type': 'object', 'minProperties': 1, 'maxProperties': 30, 'propertyNames': IDENTIFIER, 'additionalProperties': STRING}, 'reference': STRING, 'documents': array(obj({'id': IDENTIFIER, 'text': STRING}, ('id', 'text')), 100), 'evaluator': obj({'backend': {'enum': ['builtin', 'ragas', 'deepeval']}, 'max_model_calls_per_trial': number(2, 100, True)}, ('backend',))}, ('dimensions',))
GRADER['properties']['rubric'] = RUBRIC
ASSET_SCHEMAS['suite']['properties']['judge']['properties']['rubric'] = RUBRIC
ASSET_SCHEMAS['workload']['properties']['judging']['properties']['rubric'] = RUBRIC
ASSET_SCHEMAS['target']['properties']['mapping'] = obj({'method': {'enum': ['POST', 'PUT']}, 'path': {'type': 'string', 'pattern': '^/[^/]', 'maxLength': 2048}, 'request': OBJECT, 'response': obj({k: STRING for k in ('text', 'remote_session_id', 'usage')}, ('text',))}, ('path', 'request', 'response'))
SYNC_MAPPING = ASSET_SCHEMAS['target']['properties']['mapping']
MAPPED_ENDPOINT = obj({'method': {'enum': ['GET', 'POST', 'PUT', 'DELETE']}, 'path': {'type': 'string', 'pattern': '^/[^/]', 'maxLength': 2048}, 'request': OBJECT}, ('method', 'path'))
ASYNC_MAPPING = obj({
    'mode': {'const': 'async'}, **{name: MAPPED_ENDPOINT for name in ('start', 'status', 'message', 'cancel', 'lookup', 'cleanup')},
    'poll_interval_seconds': number(.01, 30),
    'response': obj({**{name: STRING for name in ('run_id', 'request_id', 'status', 'snapshot_seq', 'text', 'data', 'remote_session_id', 'input_request', 'usage', 'error')},
        'status_map': {'type': 'object', 'minProperties': 1, 'maxProperties': 30, 'additionalProperties': {'enum': ['queued', 'running', 'awaiting_input', 'cancelling', 'completed', 'failed', 'cancelled']}}}, ('run_id', 'request_id', 'status', 'status_map')),
}, ('mode', 'start', 'status', 'response'))
ASSET_SCHEMAS['target']['properties']['mapping'] = {
    'if': {'required': ['mode'], 'properties': {'mode': {'const': 'async'}}},
    'then': ASYNC_MAPPING, 'else': SYNC_MAPPING,
}
ASSET_SCHEMAS['mapping']['properties'].update({'events': STRING, 'output': STRING, 'handoffs': STRING, 'completeness': obj({k: {'enum': ['complete', 'partial', 'unknown', 'unavailable']} for k in ('messages', 'tools', 'usage', 'timing', 'handoffs')}), 'fields': {'type': 'object', 'maxProperties': 200, 'additionalProperties': STRING}})
ASSET_SCHEMAS['profile']['properties']['dimension_weights'] = {'type': 'object', 'minProperties': 1, 'maxProperties': 100, 'propertyNames': IDENTIFIER, 'additionalProperties': number(.000001, 1)}
ASSET_SCHEMAS['fixture']['properties']['state_query'] = obj({'handler_ref': STRING, 'consistency': STRING}, ('handler_ref',))
FAULT = obj({'id': IDENTIFIER, 'tool': STRING, 'on_execution': number(1, 1000, True), 'phase': {'const': 'after_commit_before_response'}, 'effect': {'const': 'drop_response'}, 'max_injections': number(1, 1000, True)}, ('id', 'tool', 'on_execution', 'phase', 'effect', 'max_injections'))
ASSET_SCHEMAS['fixture']['properties']['scenarios'] = {'type': 'object', 'minProperties': 1, 'maxProperties': 100, 'propertyNames': IDENTIFIER, 'additionalProperties': obj({'faults': array(FAULT, 100)})}
ASSET_SCHEMAS['generation_recipe']['properties']['mutation_bounds'] = obj({'quantity': obj({'minimum': number(1, 1000, True), 'maximum': number(1, 1000, True)}, ('minimum', 'maximum')), 'budget_fen': obj({'minimum': number(0, 100000000, True), 'maximum': number(0, 100000000, True)}, ('minimum', 'maximum')), 'require_confirmation': {'const': True}, 'payment_forbidden': {'const': True}, 'fixture_scenarios': array(IDENTIFIER, 100, 1)})
ASSET_SCHEMAS['generation_recipe']['properties']['difficulty_levels'] = {**array({'enum': ['easy', 'medium', 'hard']}, 3, 1), 'uniqueItems': True}


def canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode()


def digest(value: Any) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def loads(raw: str | bytes):
    def pairs(rows):
        result = {}
        for key, value in rows:
            if key in result:
                raise ValueError(f"Duplicate JSON key: {key}")
            result[key] = value
        return result
    value = json.loads(raw, object_pairs_hook=pairs, parse_constant=lambda _: (_ for _ in ()).throw(ValueError("Non-finite JSON")))
    bounded(value)
    return value


def bounded(value, depth=0):
    if depth > 40:
        raise ValueError("JSON nesting exceeds 40")
    if isinstance(value, dict):
        if len(value) > 10000:
            raise ValueError("Object field budget exceeded")
        for child in value.values():
            bounded(child, depth + 1)
    elif isinstance(value, list):
        if len(value) > 10000:
            raise ValueError("Array budget exceeded")
        for child in value:
            bounded(child, depth + 1)
    elif isinstance(value, str) and len(value) > 1000000:
        raise ValueError("String budget exceeded")
    if depth == 0:
        canonical(value)


def unique(rows, key="id"):
    values = [row[key] for row in rows]
    if len(values) != len(set(values)):
        raise ValueError(f"Duplicate {key}")


def validate_asset(kind: str, value: dict):
    if kind not in ASSET_SCHEMAS:
        raise ValueError(f"Unknown evaluation asset: {kind}")
    bounded(value)
    if errors := schema_errors(value, ASSET_SCHEMAS[kind]):
        raise ValueError("; ".join(errors))
    if kind == 'mapping':
        trace_mapping_fields(value)
    for name in ("cases", "graders", "tools", "jobs", "sources", "families", "steps", 'phases'):
        if name in value:
            unique(value[name])
    if kind == "profile":
        from iatest.evaluation.metrics import DIAGNOSTIC_ONLY
        if DIAGNOSTIC_ONLY.intersection(value.get('critical_metrics', [])):
            raise ValueError('Diagnostic-only metrics cannot be critical metrics')
        unique(value.get('selected_metrics', []))
        unique(value.get('metric_thresholds', []), 'metric_id')
        weights = value["dimension_weights"]
        if not weights or any(type(n) not in (int, float) or n <= 0 for n in weights.values()) or abs(sum(weights.values()) - 1) > 1e-9:
            raise ValueError("Profile dimension weights must sum to one")
    if kind == "tool_catalog":
        for tool in value["tools"]:
            check_schema(tool["input_schema"])
            check_schema(tool["output_schema"])
    if kind == 'fixture':
        for scenario in value['scenarios'].values(): unique(scenario.get('faults', []))
    if kind == 'workload' and 'window_gates' in value:
        if not any(k in value['window_gates'] for k in ('min_cohort_success_rate','max_p95_completed_ms','min_required_evidence_coverage')):
            raise ValueError('Window gates require an explicit quality, latency or evidence threshold')
    if kind == "oracle":
        for grader in value["graders"]:
            responses=grader.get('response_assertions',[])
            unique(responses,'message_id')
            if not {r['message_id'] for r in responses} <= set(grader.get('required_message_ids',[])):
                raise ValueError('Response expectations must bind required public messages')
            blocks=[grader.get('assertions',[]),*[r['assertions'] for r in responses]]
            for block in blocks: unique(block)
            for assertion in (a for block in blocks for a in block):
                if assertion["op"] != "exists" and "expected" not in assertion:
                    raise ValueError("Assertion requires an explicit expected value")
                pointer({}, assertion["path"])
                if assertion["op"] == "schema":
                    check_schema(assertion["expected"])
    if kind == "target" and value["adapter"] in {"http_standard", "http_mapping"}:
        from iatest.ai.connections import endpoint_origin
        endpoint_origin(value.get("endpoint", {}).get("base_url", ""), allow_http=True)
        if not value.get("auth", {}).get("connection_ref"):
            raise ValueError("External targets require an enrolled connection reference")
        if value["adapter"] == "http_standard" and not value.get("remote_identity"):
            raise ValueError("Standard targets require pinned remote identity")
        if value['adapter'] == 'http_mapping':
            from iatest.evaluation.http_mapping import validate_mapping
            validate_mapping(value)
    if kind == "suite":
        if value["evaluation_mode"] not in {"active", 'verified_history'} and value["purpose"] != "diagnostic":
            raise ValueError("Passive/replay cannot provide a release gate")
        if value["purpose"] == "release_gate" and not value.get("gates"):
            raise ValueError("Release suite requires nonempty gates")
    if kind == "generation_recipe" and sum(value["coverage_quotas"].values()) != value["requested_cases"]:
        raise ValueError("Generation quotas do not match requested cases")
    if kind == 'generation_recipe':
        for bound in ('quantity', 'budget_fen'):
            limits = value.get('mutation_bounds', {}).get(bound)
            if limits and limits['minimum'] > limits['maximum']: raise ValueError('Mutation bounds minimum exceeds maximum')
    if kind == 'refresh_policy':
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from apscheduler.triggers.cron import CronTrigger
        for job in value['jobs']:
            if job.get('fallback_trigger', {}).get('type') in {'event', 'date'}:
                raise ValueError('Fallback trigger must be a recurring interval or cron')
            for trigger in [job['trigger'], *([job['fallback_trigger']] if job.get('fallback_trigger') else [])]:
                if trigger.get('timezone'):
                    try: ZoneInfo(trigger['timezone'])
                    except KeyError as exc: raise ValueError('Invalid schedule timezone') from exc
                if trigger['type'] == 'cron': CronTrigger.from_crontab(trigger['cron'], timezone=trigger['timezone'])
                for field in ('start_at', 'run_at'):
                    if trigger.get(field):
                        stamp = datetime.fromisoformat(trigger[field])
                        if stamp.tzinfo is None: raise ValueError('Schedule ' + field + ' requires an explicit timezone')
                if trigger.get('run_at') and trigger.get('start_at') and datetime.fromisoformat(trigger['run_at']) < datetime.fromisoformat(trigger['start_at']):
                    raise ValueError('Schedule run_at precedes start_at')
    if kind == "user_driver" and any(step["message"]["role"] != "user" for step in value["steps"]):
        raise ValueError("Scripted user messages must have role=user")
    if kind == "user_driver":
        unique([s["message"] for s in value["steps"]])
    if kind == "dataset":
        from iatest.evaluation.dataset_governance import validate_families
        validate_families(value["cases"])
        for case in value["cases"]:
            unique(case["input"]["messages"])
    return value


def references(value):
    if isinstance(value, dict):
        for key, child in value.items():
            if key.endswith(("_ref", "_refs")):
                for ref in child if isinstance(child, list) else [child]:
                    if isinstance(ref, str) and ref.startswith("assets/agent/"):
                        yield ref
            yield from references(child)
    elif isinstance(value, list):
        for child in value:
            yield from references(child)


MISSING = object()


def pointer(value, path: str, default=MISSING):
    if path == "":
        return value
    if not isinstance(path, str) or not path.startswith("/") or len(path.split("/")) > 40 or re.search(r'~(?![01])', path):
        raise ValueError("Expected bounded JSON Pointer")
    try:
        for part in path.split("/")[1:]:
            part = part.replace("~1", "/").replace("~0", "~")
            if isinstance(value, list):
                if not re.fullmatch(r"0|[1-9][0-9]*", part):
                    return default
                value = value[int(part)]
            else:
                value = value[part]
        return value
    except (KeyError, IndexError, TypeError):
        return default


def strict_equal(a, b):
    if type(a) is not type(b):
        return type(a) in (int, float) and type(b) in (int, float) and a == b
    return canonical(a) == canonical(b)
