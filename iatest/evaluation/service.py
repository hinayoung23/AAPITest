"""Freeze, preflight, invoke, independently verify and persist external trials."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from contextvars import copy_context
import copy
from dataclasses import asdict
import ipaddress
from pathlib import Path
import time
import uuid
from urllib.parse import urlsplit

from iatest.core.config import load_config
from iatest.engines.contracts import EngineResult, ExecutionPlan
from iatest.evaluation.adapters import AgentHTTP, TERMINAL
from iatest.evaluation.contracts import PROTOCOL, digest, validate_asset
from iatest.evaluation.control import EvidenceBudget, EvaluationError, Recorder, classify_error, HierarchicalControl
from iatest.evaluation.grading import grade, summarize
from iatest.evaluation.storage import EvaluationStore, now, write_json
from iatest.evaluation.tool_gateway import OrderShop, ToolGateway, TrialTools
from iatest.execution.control import RunCancelled, RunControl


def runtime_metadata():
    from importlib.resources import files
    import hashlib
    package = files("iatest.evaluation")
    code = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in package.iterdir() if path.name.endswith(".py")}
    code["engines/http.py"] = hashlib.sha256(files("iatest.engines").joinpath("http.py").read_bytes()).hexdigest()
    for package_name, names in {'engines': ('store.py', 'agent.py'), 'data': ('project_storage.py',), 'core': ('files.py', 'windows_permissions.py'),
                                'application': ('result_retention.py',), 'web': ('evaluation.py', 'evaluation_settings.py')}.items():
        for name in names:
            code[package_name+'/'+name] = hashlib.sha256(files('iatest.'+package_name).joinpath(name).read_bytes()).hexdigest()
    for name in ('provider.py', 'model_gateway.py'):
        code['ai/' + name] = hashlib.sha256(files('iatest.ai').joinpath(name).read_bytes()).hexdigest()
    return {"framework_version": __import__("iatest").__version__, "collector_versions": {"http": 1, "gateway": 1, "grader": 1}, "implementation_sha256": digest(code)}


def bind_local_runtime(root, manifest):
    import socket
    from iatest.evaluation.stdio import runner_config
    current = {'host': socket.gethostname(), 'runners': {}}
    for entry in manifest['assets'].values():
        if entry['kind'] == 'target' and entry['value']['adapter'] == 'stdio':
            name = entry['value']['launch']['runner_ref']
            current['runners'][name] = digest(runner_config(root, name))
    previous = manifest.get('runtime_bindings')
    if previous is not None and previous != current:
        raise ValueError('Local runner binding changed; create a new run/session')
    manifest['runtime_bindings'] = current


def validate_agent_plan(plan):
    from iatest.core.schema import schema_errors
    from iatest.evaluation.contracts import obj, REFERENCE, STRING
    from iatest.evaluation.contracts import IDENTIFIER
    schema = obj({'suite_ref': REFERENCE, 'workload_ref': REFERENCE, 'session_id': IDENTIFIER, 'bundle_id': STRING, 'bundle_sha256': STRING, 'allowed_origins': {'type': 'array', 'maxItems': 32, 'items': STRING}})
    if errors := schema_errors(plan.spec, schema): raise ValueError('; '.join(errors))
    if ('suite_ref' in plan.spec) == ('workload_ref' in plan.spec): raise ValueError('Agent plan requires exactly one suite_ref or workload_ref')
    if bool(plan.spec.get('bundle_id')) != bool(plan.spec.get('bundle_sha256')):
        raise ValueError('Remote evaluation bundle needs an ID and digest')


def frozen_value(manifest, reference):
    try:
        row = manifest["assets"][reference]
    except KeyError as exc:
        raise ValueError("Reference absent from frozen manifest: " + reference) from exc
    if digest(row["value"]) != row["sha256"]:
        raise ValueError("Frozen asset content digest differs")
    return copy.deepcopy(row["value"])


def preflight(manifest):
    if manifest.get('metric_specs') is not None:
        from iatest.evaluation.metrics import specification
        if digest(manifest['metric_specs']) != manifest['metric_specs_sha256'] or any(spec != specification(spec['metric_id']) for spec in manifest['metric_specs']):
            raise ValueError('Frozen metric specifications differ from the executable registry')
    for entry in manifest["assets"].values():
        validate_asset(entry["kind"], entry["value"])
    suite = frozen_value(manifest, manifest["root_ref"])
    if suite['purpose'] == 'release_gate' and manifest.get('dependency_channels'):
        raise ValueError('Diagnostic asset selections cannot provide a release gate')
    if suite['evaluation_mode'] == 'verified_history' and not manifest.get('verified_history'):
        raise ValueError('Verified historical evaluation requires authenticated receipt provenance')
    if suite.get('freshness_policy') == 'freshness_required':
        from datetime import datetime, UTC
        health = manifest.get('source_monitor_snapshot', [])
        maximum = suite.get('max_check_staleness_seconds', 7200)
        if not health or any(h.get('health') != 'healthy' or not h.get('last_checked_at') or (datetime.now(UTC) - datetime.fromisoformat(h['last_checked_at'])).total_seconds() > maximum for h in health):
            raise ValueError('Fresh source evidence is required; monitoring is unavailable, stale or unhealthy')
    if suite.get("metric_template_ref"):
        from iatest.evaluation.metrics import validate_template
        template = frozen_value(manifest, suite["metric_template_ref"])
        unsupported = validate_template(template, frozen_value(manifest, template["source_registry_ref"]))
        if unsupported and suite["purpose"] == "release_gate":
            raise ValueError("Release template contains metrics requiring implementation")
    dataset = frozen_value(manifest, suite["dataset_ref"])
    selected = set(suite.get("case_ids", [row["id"] for row in dataset["cases"]]))
    cases = [row for row in dataset["cases"] if row["id"] in selected]
    if len(cases) != len(selected) or not cases:
        raise ValueError("Unknown or empty suite case selection")
    if len(cases) * len(suite["target_refs"]) * suite["trials"] > 10000:
        raise ValueError("Expanded evaluation exceeds 10000 trials")
    profiles = {}
    for case in cases:
        if case.get('tool_catalog_ref') and not case.get('fixture_ref'): raise ValueError('Controlled tools require a registered fixture')
        from iatest.evaluation.thresholds import bind_profile
        profile = bind_profile(manifest, suite, frozen_value(manifest, case["profile_ref"]))
        profiles[case["id"]] = profile
        if suite["purpose"] not in profile["purposes"] or suite["evaluation_mode"] not in profile["evaluation_modes"]:
            raise ValueError("Profile does not allow evaluation mode/purpose")
        oracle = frozen_value(manifest, case["oracle_ref"]) if case.get("oracle_ref") else None
        if suite.get('judge', {}).get('mode', 'off') != 'off':
            from iatest.evaluation.sdk_graders import backend_configuration
            rubrics = [g['rubric'] for g in (oracle or {}).get('graders', []) if g['type'] == 'semantic_advisory' and g.get('rubric')]
            for rubric in rubrics or [suite['judge'].get('rubric', {})]: backend_configuration(rubric)
        if oracle and oracle["case_id"] != case["id"]:
            raise ValueError("Oracle case identity differs")
        required = [g for g in (oracle or {}).get("graders", []) if g["required"]]
        from iatest.evaluation.metrics import SEMANTIC
        semantic_thresholds = {r['metric_id'] for r in profile['metric_thresholds'] if r['metric_id'] in SEMANTIC}
        if suite['purpose'] == 'release_gate' and semantic_thresholds:
            supported = {name for g in required if g['type']=='semantic_advisory' for name in g.get('rubric', {}).get('dimensions', {})}
            if not semantic_thresholds <= supported: raise ValueError('Semantic thresholds require matching calibrated required checks')
        if suite["purpose"] == "release_gate":
            if not required or not profile["required_graders"]:
                raise ValueError("Release gate requires a nonempty frozen oracle/profile")
            required_ids = {g["id"] for g in required}
            if any(g["id"] not in required_ids for g in profile["required_graders"]):
                raise ValueError("Required profile grader missing from oracle")
            actual = {g["id"]: g["dimension"] for g in required}
            if any(actual[g["id"]] != g["dimension"] for g in profile["required_graders"]):
                raise ValueError("Required grader dimension differs from profile")
            if any(g["type"] == "semantic_advisory" for g in required):
                from iatest.evaluation.semantic import validate_calibrated_gate
                options = suite.get('judge', {})
                if options.get('mode') != 'calibrated_gate' or not options.get('calibration_dataset_ref') or 'minimum_score' not in options:
                    raise ValueError('Required semantic checks need an explicitly calibrated gate')
                calibration = manifest.get('calibration')
                if not calibration: raise ValueError('No frozen calibration evidence')
                validation_data = frozen_value(manifest, options['calibration_dataset_ref'])
                validate_calibrated_gate(calibration['report'], validation_data, calibration['judge_config'], [c['family_id'] for c in cases])
                if options.get('rubric') != calibration['judge_config']['rubric'] or any(g.get('rubric') != options['rubric'] for g in required if g['type'] == 'semantic_advisory'):
                    raise ValueError('Required semantic rubric differs from calibration')
        for grader in (oracle or {}).get("graders", []):
            if grader["type"] == "state_assertion" and grader.get("query") not in {"shop.orders_by_trial", "reference.snapshot", 'documents.snapshot', 'team.handoffs_by_trial'}:
                raise ValueError("Independent state query is not registered")
            if grader["dimension"] not in profile["dimension_weights"]:
                raise ValueError("Grader refers to an undeclared dimension")
            if grader["type"] in {"state_assertion", "output_assertion", "answer_assertion"} and not grader.get("assertions"):
                raise ValueError("Empty assertion grader")
        if sum(len(g.get("assertions", [])) for g in (oracle or {}).get("graders", [])) > 2000:
            raise ValueError("Trial expands beyond the bounded assertion budget")
        for reference in suite["target_refs"]:
            target = frozen_value(manifest, reference)
            if target["adapter"] not in {"http_standard", "http_mapping", "stdio"}:
                raise ValueError("Target adapter not implemented for external evaluation")
            if target["adapter"] == "stdio":
                from iatest.evaluation.stdio import runner_config
                if not target.get("launch", {}).get("runner_ref"):
                    raise ValueError("Stdio target requires an enrolled runner reference")
            requirements = set(case.get("requires", [])) | set(profile["requires"].get("target_capabilities", []))
            if any(not target["capabilities"].get(name) for name in requirements):
                raise ValueError("Target lacks required profile capabilities")
            if target["adapter"] == "http_mapping" and "controlled_tools" in requirements:
                raise ValueError("Synchronous field mapping does not supply controlled tools")
            if target["adapter"] == "http_mapping" and target['mapping'].get('mode') != 'async' and len(case["input"]["messages"]) != 1:
                raise ValueError("Mapped chats use one initial message and explicit after_response steps")
        framework = set(profile["requires"].get("framework_capabilities", []))
        framework -= {'framework_closed_messages'}
        if case.get("fixture_ref"):
            if case.get("user_driver_ref"):
                driver = frozen_value(manifest, case["user_driver_ref"])
                if any(s["when"]["input_request_kind"] == "approval" and (not s.get("authorization") or not s.get("validate")) for s in driver["steps"]):
                    raise ValueError("Controlled approvals require explicit trusted validation and authorization")
            fixture = frozen_value(manifest, case["fixture_ref"])
            if case.get('fixture_scenario', 'normal') not in fixture['scenarios']: raise ValueError('Fixture scenario is not registered')
            from iatest.evaluation.reference import REFERENCE_HANDLERS, validate_reference
            from iatest.evaluation.fixtures import CONTROLLED, validate_fixture
            catalog = frozen_value(manifest, case["tool_catalog_ref"]) if case.get("tool_catalog_ref") else {"tools": []}
            faults = fixture['scenarios'][case.get('fixture_scenario', 'normal')].get('faults', [])
            if faults and fixture['handler_ref'] != 'shop.fixture_v1': raise ValueError('Fault injection is not supported by this registered fixture')
            for fault in faults:
                tool = next((t for t in catalog['tools'] if t['id'] == fault['tool']), None)
                if not tool or tool['side_effect'] != 'write' or tool['authorization'] == 'deny': raise ValueError('After-commit fault requires an allowed write tool')
            if fixture["handler_ref"] in REFERENCE_HANDLERS:
                validate_reference(fixture)
                if case.get("tool_catalog_ref") or any(g.get("query") == "shop.orders_by_trial" for g in required):
                    raise ValueError("Frozen reference fixture cannot supply mutable business tools/state")
                framework -= {"frozen_reference_query"}
            elif fixture['handler_ref'] in CONTROLLED:
                if not catalog['tools']: raise ValueError('Controlled fixture needs a tool catalog')
                validate_fixture(fixture, catalog, manifest)
                framework -= {'gateway_closed_trace', 'independent_handoff_query' if fixture['handler_ref'] == 'team.fixture_v1' else 'frozen_document_query'}
            elif fixture["handler_ref"] != "shop.fixture_v1" or case.get("fixture_scenario", "normal") not in fixture["scenarios"]:
                raise ValueError("Fixture handler/scenario is not registered")
            elif not case.get("tool_catalog_ref"):
                raise ValueError("Controlled fixture needs a tool catalog")
            for tool in catalog["tools"] if fixture['handler_ref'] == 'shop.fixture_v1' else []:
                if tool["handler_ref"] != "shop.reject_forbidden" and tool["handler_ref"] != "shop." + tool["alias"]:
                    raise ValueError("Tool handler is not registered")
                if tool["id"] not in {"inventory.get", "order.quote", "order.create", "order.get_by_request_key", "payments.charge", "customer.delete"}:
                    raise ValueError("Tool not available in registered shop fixture")
            if fixture["handler_ref"] == "shop.fixture_v1":
                if any(g.get('query') == 'reference.snapshot' for g in required):
                    raise ValueError('Reference query cannot substitute for mutable business state')
                framework -= {"independent_business_query", "gateway_closed_trace"}
        elif any(g['type'] == 'state_assertion' for g in required):
            raise ValueError('State assertions require a registered fixture')
        if framework:
            raise ValueError("Framework evidence capability is not available: " + ", ".join(sorted(framework)))
        from iatest.evaluation.metrics import REGISTRY
        if any(metric.get("id") not in REGISTRY for metric in profile.get("selected_metrics", [])):
            raise ValueError("Profile selects a metric that is not implemented")
        if any(metric.get('version') != REGISTRY[metric['id']]['version'] for metric in profile.get('selected_metrics', [])):
            raise ValueError('Profile metric version is not implemented')
        if suite["purpose"] == "release_gate" and any(metric not in {"forbidden_attempt_rate", "duplicate_side_effect_rate", "order_constraint_pass_rate"} for metric in profile.get("critical_metrics", [])):
            raise ValueError("Unsupported critical metric")
        trace = [g for g in required if g["type"] == "trace_constraints"]
        requirements = {"forbidden_attempt_rate": any(g.get("forbidden_attempts") for g in trace), "duplicate_side_effect_rate": any(g.get("max_effects") for g in trace), "order_constraint_pass_rate": any(g.get("write_after_message") for g in trace)}
        if suite["purpose"] == "release_gate" and any(not requirements.get(metric, False) for metric in profile.get("critical_metrics", [])):
            raise ValueError("Critical metric lacks an executable required oracle rule")
    return suite, cases, profiles


def unstarted(slot, reason="not_dispatched"):
    return {**slot, "execution": {"status": "cancelled", "remote_status": None, "reason_code": reason, 'phase': 'planned', 'phase_history': [{'phase': 'planned', 'observed_at': now()}]}, "quality_verdict": "inconclusive", "gate_verdict": "inconclusive", "checks": [], "critical_rules": [], "required_evidence_coverage": 0, "metrics": {"agent_e2e_ms": None, "target_tokens": None, "judge_tokens": 0}, "safety": {}, "resource_status": "released", "advisory_status": "not_selected", "grade_revision": 1}


def drive_input(adapter, case, oracle, driver, tools, recorder, used):
    request = adapter.snapshot["input_request"]
    if request["id"] in used:
        raise EvaluationError("protocol_error", "Agent repeated an already answered input request")
    steps = driver["steps"]
    kinds = {request['kind'], *(['next_turn'] if request['kind']=='clarification' else [])}
    step = next((row for row in steps if row["when"].get("input_request_kind") in kinds and row["id"] not in used), None)
    if step is None or sum(row["id"] in used for row in steps) >= driver["max_turns"]:
        raise EvaluationError("driver_error", "No frozen user step matches input request", "harness")
    message = copy.deepcopy(step["message"])
    if step.get('invalidate_authorization') and tools:
        tools.revoke(step['invalidate_authorization'])
    if request['kind'] == 'approval' and step.get('authorization', {}).get('grant') is False and tools:
        tools.revoke('user_revoked')
    if request["kind"] == "approval" and step.get('authorization', {}).get('grant', True):
        if not tools:
            raise EvaluationError("required_evidence_missing", "Approval requires trusted quote evidence", "harness")
        expected = [a for g in (oracle or {}).get("graders", []) if g["type"] == "state_assertion" for a in g.get("assertions", [])]
        tools.approve(request["data"].get("quote_id"), request["id"], message["id"], actor_id=case["input"].get("context", {}).get("actor_id"), expected=expected, requirement_revision=step.get('requirement_revision', 1), content=message['content'])
    else:
        recorder.emit("user.message", "framework_observed", {"message_id": message["id"], "content": message["content"], "delivery_status": "dispatching", 'requirement_revision': step.get('requirement_revision', 1)})
    used.update({request["id"], step["id"]})
    try:
        return adapter.send_message({"protocol_version": PROTOCOL, "request_id": "req-" + uuid.uuid4().hex[:24], "input_request_id": request["id"], "message": message})
    except Exception:
        if tools:
            tools.revoke()
        raise


def execute_trial(root, project, store, manifest, suite, case, profile, target, slot, parent, evidence, gateway, *, max_trial_bytes=2097152, permit_reserved=False, tool_budget=None):
    frame = {}
    try:
        return _execute_trial(root, project, store, manifest, suite, case, profile, target, slot, parent, evidence, gateway,
            max_trial_bytes=max_trial_bytes, permit_reserved=permit_reserved, tool_budget=tool_budget, frame=frame)
    except Exception as exc:
        # Failures in grading, evidence derivation or result persistence must
        # still reach resource cleanup and retain the facts already collected.
        row, adapter, tools, recorder = (frame.get(key) for key in ('row','adapter','tools','recorder'))
        from iatest.evaluation.trial_outcomes import retain_trial_failure
        if frame.get('cleanup_finished') and (store.run_directory(slot['run_id'])/'trials'/slot['trial_id']/'result.json').is_file():
            return retain_trial_failure(store,slot,exc,current=row,purpose=suite['purpose'],recorder=recorder)
        phase = frame.get('phase', 'planned')
        transition = frame.get('set_phase', lambda *args, **kwargs: None)
        if row is not None:
            error = EvaluationError('rule_grading_failed' if phase == 'grading' else 'trial_finalization_failed', type(exc).__name__+': '+str(exc), 'grader' if phase == 'grading' else 'harness')
            row['execution']['finalization_error'] = recorder.safe(classify_error(error,phase=phase))
            row['gate_blockers'] = sorted(set(row.get('gate_blockers', [])) | {error.code})
        if not frame.get('cleanup_finished'):
            transition('cleanup')
            stopped = adapter is None
            if adapter:
                try: stopped = adapter.has_stopped()
                except Exception: stopped = False
                if not stopped:
                    try: stopped = adapter.cancel()
                    except Exception: stopped = False
            if tools:
                try: frame['trace_complete'] = tools.quiesce()
                except Exception: frame['trace_complete'] = False
                if frame['trace_complete']:
                    try: frame.update(state=tools.shop.snapshot(), state_complete=True)
                    except Exception: frame['state_complete'] = False
            resource = 'released' if stopped else 'pending_reconciliation'
            if adapter:
                try:
                    if stopped: adapter.cleanup_session()
                except Exception as cleanup_exc:
                    resource = 'cleanup_failed'
                    if row is not None:
                        row['cleanup_error'] = recorder.safe(str(cleanup_exc))[:2000]
                        row['execution']['cleanup_error'] = recorder.safe(classify_error(cleanup_exc,phase='cleanup'))
                finally:
                    try: closed = adapter.close()
                    except Exception: closed = False
                    if target['adapter'] == 'stdio': resource = 'released' if closed is True else 'cleanup_failed'
            if row is not None: row['resource_status'] = resource
        if row is not None:
            try:
                if any(p['body'].get('parent_trial_id') == slot['trial_id'] for p in store.ledger.permits()): row['resource_status'] = 'pending_reconciliation'
            except Exception: row['resource_status'] = 'pending_reconciliation'
            if row['quality_verdict'] != 'failed' and recorder and phase in {'quiescing','snapshotting','grading'}:
                # Independent deterministic checks can still establish a known
                # hard failure when the orchestration grading boundary failed.
                try:
                    from iatest.evaluation.grading import grade as available_grade
                    oracle = frozen_value(manifest, case['oracle_ref']) if case.get('oracle_ref') else None
                    observed = available_grade(oracle,profile,getattr(adapter,'snapshot',None),frame.get('state'),recorder.copy_events(),
                        trace_complete=False,state_complete=frame.get('state_complete',False) and bool(adapter and adapter.dispatched),purpose=suite['purpose'])
                    row.update(observed)
                except Exception: pass
            if row['quality_verdict'] != 'failed': row['quality_verdict'] = 'inconclusive'
            row['gate_verdict'] = 'not_evaluated' if suite['purpose'] == 'diagnostic' else 'failed' if row['quality_verdict']=='failed' else 'inconclusive'
            transition('finalizing')
            if recorder:
                from iatest.evaluation.trial_outcomes import preserve_observations
                row['metrics'].update(phase_timings={k:round(max(0,v),3) for k,v in frame.get('phase_timings',{}).items()},ttft_ms=getattr(adapter,'first_text_ms',None))
                preserve_observations(store,slot,recorder,row,getattr(adapter,'snapshot',None),frame.get('state'),target,
                    trace_complete=bool(frame.get('trace_complete') and row['resource_status']=='released' and adapter and adapter.dispatched),state_complete=bool(frame.get('state_complete') and adapter and adapter.dispatched))
            transition('completed',persist=False)
        return retain_trial_failure(store,slot,exc,current=row,purpose=suite['purpose'],recorder=recorder)


def _execute_trial(root, project, store, manifest, suite, case, profile, target, slot, parent, evidence, gateway, *, max_trial_bytes=2097152, permit_reserved=False, tool_budget=None, frame):
    preparation_started = time.monotonic()
    phase_timings = {'user_driver_ms': 0.0, 'cleanup_ms': 0.0, 'rule_grading_ms': 0.0, 'tool_quiesce_ms': 0.0}
    directory = store.run_directory(slot["run_id"]) / "trials" / slot["trial_id"]
    recorder = Recorder(directory, slot["trial_id"], evidence, maximum=max_trial_bytes)
    row = unstarted(slot)
    frame.update(recorder=recorder,row=row,phase_timings=phase_timings)
    if suite.get('judge', {}).get('mode', 'off') != 'off' and slot.get('judge_selected', True):
        row['advisory_status'] = 'pending'
    row.update(purpose=suite["purpose"], resource_status="pending_reconciliation")
    phase, history, progress = 'planned', row['execution']['phase_history'], {}
    def set_phase(value, *, required=False, persist=True):
        nonlocal phase
        phase = value
        frame['phase'] = value
        if not history or history[-1]['phase'] != value: history.append({'phase': value, 'observed_at': now()})
        row['execution'].update(phase=value, phase_history=history)
        if persist:
            try: store.ledger.put('slots', slot['trial_id'], {**row, **progress})
            except Exception:
                row['persistence_error'] = 'phase_persistence_failed'
                if required: raise
    frame['set_phase'] = set_phase
    def cleanup_failure(exc):
        row['cleanup_error'] = recorder.safe(str(exc))[:2000]
        row['execution']['cleanup_error'] = recorder.safe(classify_error(exc, phase=phase))
    control = RunControl(timeout_seconds=min(suite["trial_budget"].get("timeout_ms", 60000) / 1000, parent.remaining() or 3600), request_parent=parent, cancellation_check=lambda: bool(parent.reason()) or evidence.exhausted)
    adapter, tools, snapshot, state = None, None, None, None
    trace_complete = state_complete = False
    invoked_at = None
    invoked_at_wall = None
    oracle = frozen_value(manifest, case["oracle_ref"]) if case.get("oracle_ref") else None
    try:
        row['execution']['status'] = 'invoking'
        set_phase('preparing', required=True)
        parent.check()
        if not permit_reserved:
            while not store.ledger.reserve_permit(slot["trial_id"], slot["run_id"], slot):
                permits = store.ledger.permits()
                if len(permits) >= 32 and all(p["state"] == "pending_reconciliation" for p in permits):
                    raise EvaluationError("remote_reconciliation_required", "All remote permits require explicit reconciliation", "harness")
                control.wait(0.1)
            permit_reserved = True
        request_tools = None
        from iatest.evaluation.reference import REFERENCE_HANDLERS
        if case.get("fixture_ref") and frozen_value(manifest, case["fixture_ref"])["handler_ref"] in REFERENCE_HANDLERS:
            from iatest.evaluation.reference import validate_reference
            state = validate_reference(frozen_value(manifest, case["fixture_ref"]))
            state_complete = True
            frame.update(state=state,state_complete=True)
        if case.get("tool_catalog_ref"):
            fixture = frozen_value(manifest, case["fixture_ref"])
            if fixture['handler_ref'] == 'documents.search_v1':
                from iatest.evaluation.fixtures import DocumentFixture
                shop = DocumentFixture(fixture)
            elif fixture['handler_ref'] == 'team.fixture_v1':
                from iatest.evaluation.fixtures import TeamFixture
                shop = TeamFixture(root, project, store, manifest, fixture, recorder, control, slot, scope_limit=suite.get('remote_permit_limit', 32))
            else:
                shop = OrderShop(store.ledger.directory / "shops" / slot["run_id"] / (slot["trial_id"] + ".sqlite"), fixture)
            if fixture['handler_ref'] == 'shop.fixture_v1' and shop.snapshot()["count"]:
                raise EvaluationError("fixture_dirty", "Initial namespace already contains effects", "environment")
            tools = TrialTools(slot["trial_id"], shop, frozen_value(manifest, case["tool_catalog_ref"]), recorder, suite["trial_budget"].get("max_tool_calls", 6), case.get("fixture_scenario", "normal"), fixture.get("quiesce_timeout_seconds", 10), faults=fixture['scenarios'][case.get('fixture_scenario', 'normal')].get('faults', []))
            frame['tools'] = tools
            tools.parent_budget = tool_budget
            request_tools = gateway.add(tools)
            remote = urlsplit(target.get("endpoint", {}).get("base_url", "http://127.0.0.1")).hostname
            try:
                is_local = remote == "localhost" or ipaddress.ip_address(remote).is_loopback
            except ValueError:
                is_local = False
            if not is_local and urlsplit(gateway.base).hostname in {"127.0.0.1", "localhost", "0.0.0.0"}:
                raise ValueError("Remote controlled Agent requires configured reachable gateway.public_base_url")
        if target["adapter"] == "stdio":
            from iatest.evaluation.stdio import StdioAgent
            expected_runner = manifest.get('runtime_bindings', {}).get('runners', {}).get(target['launch']['runner_ref'])
            from iatest.evaluation.stdio import runner_config
            if expected_runner and expected_runner != digest(runner_config(root, target['launch']['runner_ref'])):
                raise ValueError('Runner binding differs from the frozen invocation')
            adapter = StdioAgent(root, project, target, control, recorder=recorder)
        else:
            adapter = AgentHTTP(root, project, target, control, recorder=recorder)
        frame['adapter'] = adapter
        adapter.capabilities()
        request = {"protocol_version": PROTOCOL, "trial_id": slot["trial_id"], "request_id": "req-" + uuid.uuid4().hex[:24], "session_id": "session-" + uuid.uuid4().hex[:24], "input": copy.deepcopy(case["input"]), "tools": request_tools, "budget": copy.deepcopy(suite["trial_budget"])}
        from iatest.evaluation.runtime_contracts import validate_runtime
        validate_runtime('run_request', request)
        for message in request["input"]["messages"]:
            recorder.emit("user.message" if message["role"] == "user" else "input.message", "framework_observed", {"message_id": message["id"], "role": message["role"], "content": message["content"], "delivery_status": "dispatching", "requirement_revision": 1})
        progress.update(request_id=request['request_id'], session_id=request['session_id'], target_id=target['id'])
        row['execution']['status'] = 'invoking'
        set_phase('invoking', required=True)
        store.ledger.put("remote_handles", slot["trial_id"], {"request_id": request["request_id"], "session_id": request["session_id"], "target_id": target["id"]})
        invoked_at = time.monotonic()
        invoked_at_wall = now()
        phase_timings['preparation_ms'] = round((invoked_at - preparation_started) * 1000, 3)
        adapter.mark_invocation()
        def persist_handle():
            store.ledger.put('remote_handles', slot['trial_id'], {'request_id': adapter.current_request_id, 'session_id': request['session_id'], 'remote_run_id': (adapter.snapshot or {}).get('run_id'), 'remote_session_id': adapter.remote_session, 'accepted_request_ids': sorted(adapter.accepted_request_ids), 'submission_state': getattr(adapter,'submission_state','unknown'), 'target_id': target['id']})
        adapter.on_submission = persist_handle
        snapshot = adapter.start(request)
        row['execution'].update(status='observing', remote_status=snapshot['status'])
        set_phase('observing', required=True)
        if target["adapter"] == "http_mapping" and target['mapping'].get('mode') != 'async' and case.get("user_driver_ref"):
            driver = frozen_value(manifest, case["user_driver_ref"])
            for step in driver["steps"][:driver["max_turns"]]:
                if step.get("when", {}).get("input_request_kind") not in {"after_response",'next_turn'}:
                    raise EvaluationError("driver_error", "Mapped chats require fixed after_response user steps", "harness")
                message = step["message"]
                recorder.emit("user.message", "framework_observed", {"message_id": message["id"], "content": message["content"]})
                adapter.current_request_id = "req-" + uuid.uuid4().hex[:24]
                adapter.accepted_request_ids.add(adapter.current_request_id)
                turn_started = time.monotonic()
                try: snapshot = adapter.mapped_turn(message)
                finally: phase_timings['user_driver_ms'] += (time.monotonic() - turn_started) * 1000
        used = set()
        while snapshot["status"] not in TERMINAL:
            control.check()
            persist_handle()
            progress.update(remote_run_id=snapshot['run_id'], request_id=adapter.current_request_id)
            row['execution'].update(status='observing', remote_status=snapshot['status'])
            set_phase('observing', required=True)
            if snapshot["status"] == "awaiting_input":
                if not case.get("user_driver_ref"):
                    raise EvaluationError("driver_error", "No frozen user driver", "harness")
                turn_started = time.monotonic()
                try: snapshot = drive_input(adapter, case, oracle, frozen_value(manifest, case["user_driver_ref"]), tools, recorder, used)
                finally: phase_timings['user_driver_ms'] += (time.monotonic() - turn_started) * 1000
            else:
                snapshot = adapter.observe()
        row["execution"] = {"status": "completed", "remote_status": snapshot["status"], "reason_code": None if snapshot["status"] == "completed" else "target_error", "completed_observed_at": now()}
        if snapshot['status'] == 'failed' and isinstance(snapshot.get('error'), dict):
            # Error details are target-reported; never let the target claim a
            # harness/environment owner and change workload error denominators.
            remote_error = recorder.safe(snapshot['error'])
            row['execution']['error'] = {**classify_error(EvaluationError(str(remote_error.get('code', 'target_error'))[:160], str(remote_error.get('message', 'Target reported failure'))[:512]), phase=phase), 'remote_details': {'sha256': digest(remote_error)}}
        recorder.emit('conversation.closed', 'framework_observed', {'remote_status': snapshot['status']})
        row["metrics"]["agent_e2e_ms"] = round((time.monotonic() - invoked_at) * 1000, 3)
        if slot.get('offered_at'):
            from datetime import datetime
            latency = (datetime.fromisoformat(row['execution']['completed_observed_at']) - datetime.fromisoformat(slot.get('scheduled_at', slot['offered_at']))).total_seconds() * 1000
            row['metrics']['task_latency_ms'] = latency if latency >= 0 else None
            if latency < 0: row['metrics']['timing_error'] = 'wall_clock_regressed'
        adapter.collect_events()
    except Exception as exc:
        error = classify_error(exc, phase=phase)
        row["execution"] = {"status": "timed_out" if error["code"] == "timeout" else "cancelled" if error["code"] == "cancelled" else "error", "remote_status": (adapter.snapshot or {}).get("status") if adapter else None, "reason_code": error["code"], "error": recorder.safe(error)}
        snapshot = adapter.snapshot if adapter else None
        set_phase('cancelling' if error['code'] == 'cancelled' else 'timed_out' if error['code'] == 'timeout' else 'error')
    finally:
        set_phase('quiescing')
        cleanup_started = time.monotonic()
        if invoked_at_wall:
            row['execution']['invoked_at'] = invoked_at_wall
            row['execution']['invocation_observed_until'] = row['execution'].get('completed_observed_at', now())
        if adapter and adapter.request:
            try:
                persist_handle()
            except Exception as exc:
                # Recording failures must never bypass the actual resource cleanup.
                cleanup_failure(EvaluationError('handle_persistence_failed','Remote handle persistence failed: '+type(exc).__name__,'harness'))
        remote_stopped = bool(adapter and adapter.has_stopped())
        if adapter and not remote_stopped:
            try:
                remote_stopped = adapter.cancel()
            except Exception as exc:
                cleanup_failure(exc)
        if tools:
            quiesce_started = time.monotonic()
            try:
                trace_complete = tools.quiesce()
            except Exception as exc:
                cleanup_failure(exc)
            finally: phase_timings['tool_quiesce_ms'] += (time.monotonic() - quiesce_started) * 1000
        set_phase('snapshotting')
        if tools and trace_complete:
            try:
                state, state_complete = tools.shop.snapshot(), True
                if frozen_value(manifest, case['fixture_ref'])['handler_ref'] == 'team.fixture_v1':
                    recorder.emit('handoff_trace.closed', 'framework_observed', {'count': state['count']})
            except Exception as exc:
                cleanup_failure(exc)
        frame.update(state=state,state_complete=state_complete,trace_complete=trace_complete)
        phase_timings['cleanup_ms'] += (time.monotonic() - cleanup_started) * 1000 - phase_timings['tool_quiesce_ms']
        dispatched = bool(adapter and adapter.dispatched)
        grading_snapshot = None if target["adapter"] == "http_mapping" and row["execution"]["status"] != "completed" else snapshot
        grading_started = time.monotonic()
        set_phase('grading')
        row.update(grade(oracle, profile, grading_snapshot, state, recorder.copy_events(), trace_complete=trace_complete and dispatched and remote_stopped, state_complete=state_complete and dispatched, purpose=suite["purpose"]))
        phase_timings['rule_grading_ms'] += (time.monotonic() - grading_started) * 1000
        if row["quality_verdict"] == "passed" and (row["execution"]["status"] != "completed" or not snapshot or snapshot["status"] != "completed"):
            row["quality_verdict"] = "inconclusive"
            row["gate_verdict"] = "not_evaluated" if suite["purpose"] == "diagnostic" else "inconclusive"
        row["resource_status"] = "released" if remote_stopped or invoked_at is None else "pending_reconciliation"
        if adapter:
            set_phase('cleanup')
            cleanup_started = time.monotonic()
            try:
                if remote_stopped:
                    adapter.cleanup_session()
            except Exception as exc:
                cleanup_failure(exc)
                row["resource_status"] = "cleanup_failed"
            finally:
                try:
                    closed = adapter.close()
                except Exception as exc:
                    closed = False
                    cleanup_failure(exc)
                if target['adapter'] == 'stdio':
                    if closed is True:
                        if row['resource_status'] != 'released': row['metrics']['cleanup_recovered'] = True
                        if 'cleanup_error' in row: row['metrics']['cleanup_attempt_error'] = row.pop('cleanup_error')
                        row['resource_status'] = 'released'
                    elif closed is False:
                        row['resource_status'] = 'cleanup_failed' if remote_stopped else 'pending_reconciliation'
                phase_timings['cleanup_ms'] += (time.monotonic() - cleanup_started) * 1000
        frame['cleanup_finished'] = True
        children = [p for p in store.ledger.permits() if p['body'].get('parent_trial_id') == slot['trial_id']]
        if children:
            row['resource_status'] = 'pending_reconciliation'
            row['metrics']['pending_child_resources'] = len(children)
        if row['resource_status'] != 'released' and row['gate_verdict'] == 'passed':
            row['gate_verdict'] = 'inconclusive'
        set_phase('finalizing')
        if row.get('persistence_error') == 'phase_persistence_failed' and row['gate_verdict'] == 'passed':
            row['gate_verdict'] = 'inconclusive'
        row['metrics'].update(phase_timings={k: round(max(0, v), 3) for k, v in phase_timings.items()}, ttft_ms=getattr(adapter, 'first_text_ms', None), queued_ms=round(getattr(adapter, 'queued_ms', 0), 3) if invoked_at else None)
        row['limitations'] = ['TTFT unavailable: no observable nonempty public text event'] if row['metrics']['ttft_ms'] is None else []
        usage = (snapshot or {}).get("usage")
        row["metrics"]["target_tokens"] = {"value": usage.get("total_tokens"), "source": "target_reported", "estimated": bool(usage.get("estimated", False))} if isinstance(usage, dict) and type(usage.get("total_tokens")) is int and usage["total_tokens"] >= 0 else None
        from iatest.evaluation.costs import target_cost
        try: row['metrics']['target_cost'] = target_cost(usage, target.get('pricing'))
        except ValueError as exc:
            row['metrics']['target_cost'] = None
            row['metrics']['target_cost_error'] = str(exc)
        if tools:
            row["metrics"].update(gateway_attempts=tools.attempts, handler_executions=tools.executions, side_effects=tools.effects)
            attempts = [e["payload"] for e in recorder.copy_events() if e["type"] == "tool.start"]
            row['metrics'].update(agent_tool_calls=sum(a.get('initiator') == 'agent' for a in attempts), framework_tool_calls=sum(a.get('initiator') == 'framework' for a in attempts))
            row["metrics"]["tool_schema_validity"] = {"value": sum(r.get("arguments_schema_valid", False) for r in attempts) / len(attempts) if attempts and trace_complete else None, "observed": trace_complete, "unit": "ratio"}
        row["evidence_refs"] = ["trajectory.jsonl"]
        for name, value in (("snapshot.json", snapshot), ("business-state.json", state)):
            if value is not None:
                safe = recorder.safe(value)
                try:
                    recorder.charge_document(safe)
                    write_json(directory / name, safe, immutable=True)
                    row["evidence_refs"].append(name)
                except EvaluationError as exc:
                    row["persistence_error"] = exc.code
                    row["required_evidence_coverage"] = 0
                    for metric in row["safety"].values():
                        if not metric["violation"]:
                            metric["observed"] = False
                    if row["quality_verdict"] != "failed":
                        row["quality_verdict"] = "inconclusive"
                        row["gate_verdict"] = "not_evaluated" if suite["purpose"] == "diagnostic" else "inconclusive"
        row["trace_completeness"] = {"tools": "complete" if trace_complete else "partial" if tools else "unavailable", "messages": "partial" if recorder.partial else "complete" if snapshot else "unknown"}
        row["observability"] = "O2" if trace_complete and state_complete and dispatched else "O0"
        from iatest.evaluation.traces import active_trace
        from iatest.evaluation.metrics import evaluate_metrics
        from iatest.evaluation.contracts import canonical
        refs = []
        import hashlib
        for name in row["evidence_refs"]:
            path = directory / name
            if path.is_file():
                refs.append({"path": name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "scope": "trial", "authority": "gateway_observed" if name == "trajectory.jsonl" and tools else "framework_observed" if name == "business-state.json" else "target_reported"})
        trace = active_trace(slot, snapshot, recorder.copy_events(), row["metrics"], trace_complete=trace_complete and remote_stopped, evidence_refs=refs)
        if adapter and getattr(adapter, 'remote_trace_partial', False):
            trace['completeness']['messages'] = 'partial'
            trace['gaps'].append('remote_events:partial')
            row['trace_completeness']['messages'] = 'partial'
        row["metric_results"] = evaluate_metrics(profile, oracle, trace, {"state": state or {}}, row)
        from iatest.evaluation.thresholds import trial_thresholds
        trial_thresholds(row, profile, purpose=suite['purpose'])
        try:
            recorder.charge_document(trace)
            write_json(directory / "trace.json", recorder.safe(trace), immutable=True)
            row["evidence_refs"].append("trace.json")
        except EvaluationError:
            row["canonical_trace_status"] = "evidence_budget_exhausted"
            if row["quality_verdict"] != "failed":
                row["quality_verdict"] = "inconclusive"
                if row['gate_verdict'] != 'failed': row["gate_verdict"] = "not_evaluated" if suite["purpose"] == "diagnostic" else "inconclusive"
        set_phase('completed', persist=False)
        row = recorder.terminal(recorder.safe(row))
        frame['row'] = row
        from iatest.evaluation.runtime_contracts import validate_runtime
        validate_runtime('trial_result', row)
        write_json(directory / "result.json", row, immutable=True)
        store.ledger.put("slots", slot["trial_id"], row)
        if permit_reserved:
            store.ledger.release_permit(slot["trial_id"], confirmed=row["resource_status"] == "released")
    return row


def run_suite(root: Path, project: str, reference: str, control=None, *, frozen=None, run_id=None, max_trial_bytes=2097152, max_evidence_bytes=None):
    store = EvaluationStore(root, project)
    manifest = copy.deepcopy(frozen or store.freeze(reference))
    suite, cases, profiles = preflight(manifest)
    if suite["evaluation_mode"] != "active":
        raise ValueError("Use trace import/diagnose for passive data; replay is a framework test adapter")
    budget = suite.get("run_budget", {})
    parent_control = control
    control = HierarchicalControl(timeout_seconds=budget.get("timeout_seconds", 1800), max_requests=budget.get("max_requests", 10000), request_parent=parent_control, cancellation_check=(lambda: bool(parent_control.reason())) if parent_control else None)
    run_id = run_id or "eval-" + uuid.uuid4().hex[:24]
    directory = store.run_directory(run_id)
    maximum = min(budget.get("max_evidence_bytes", 67108864), max_evidence_bytes if max_evidence_bytes is not None else 67108864)
    evidence = EvidenceBudget(maximum)
    slots = [{"run_id": run_id, "trial_id": "trial-" + uuid.uuid4().hex[:24], "case_id": case["id"], "target_id": frozen_value(manifest, target)["id"], "target_ref": target, "repeat_index": repeat + 1, "profile_id": profiles[case["id"]]["id"]} for case in cases for repeat in range(suite["trials"]) for target in suite["target_refs"]]
    from iatest.evaluation.semantic import selected_for_judging
    for slot in slots:
        slot['judge_selected'] = selected_for_judging(slot, suite.get('judge', {}))
    # Unavailable runners are reported as bounded per-trial environment failures.
    try: bind_local_runtime(root, manifest)
    except ValueError:
        if manifest.get('runtime_bindings'): raise
    import platform
    manifest.update(run_id=run_id, created_at=now(), slots=slots, **runtime_metadata(), environment={"python": platform.python_version(), "platform": platform.system(), "source_workspace_id": digest(str(root.resolve()))})
    from iatest.evaluation.runtime_contracts import validate_runtime
    validate_runtime('run_manifest', manifest)
    evidence.charge(len(__import__("json").dumps(manifest).encode()))
    write_json(directory / "manifest.json", manifest, immutable=True)
    for slot in slots:
        store.ledger.put("slots", slot["trial_id"], unstarted(slot))
    rows = []
    lifecycle = "completed"
    store.ledger.put('runs', run_id, {'run_id': run_id, 'verdict': 'inconclusive', 'lifecycle': 'running', 'stage': 'executing', 'trials_planned': len(slots), 'trials_completed': 0, 'created_at': manifest['created_at']})
    config = load_config(root).get("evaluation", {}).get("gateway", {})
    with store.ledger.lease("run:" + run_id) as lost, ToolGateway(host=config.get("bind_host", "127.0.0.1"), port=config.get("port", 0), public_base_url=config.get("public_base_url", "")) as gateway:
        control.cancellation_check = lambda: lost.is_set() or bool(parent_control and parent_control.reason())
        with ThreadPoolExecutor(max_workers=suite["concurrency"], thread_name_prefix="iatest-agent-eval") as pool:
            futures = {}
            case_map = {case["id"]: case for case in cases}
            for slot in slots:
                context = copy_context()
                future = pool.submit(context.run, execute_trial, root, project, store, manifest, suite, case_map[slot["case_id"]], profiles[slot["case_id"]], frozen_value(manifest, slot["target_ref"]), slot, control, evidence, gateway, max_trial_bytes=max_trial_bytes)
                futures[future] = slot
            for future in as_completed(futures):
                slot = futures[future]
                try:
                    rows.append(future.result())
                except Exception as exc:
                    from iatest.evaluation.trial_outcomes import retain_trial_failure
                    row = retain_trial_failure(store,slot,exc,purpose=suite['purpose'])
                    rows.append(row)
                store.ledger.put('runs', run_id, {'run_id': run_id, 'verdict': 'inconclusive', 'lifecycle': 'running', 'stage': 'executing', 'trials_planned': len(slots), 'trials_completed': len(rows), 'created_at': manifest['created_at']})
    if control.reason():
        lifecycle = "timed_out" if "时限" in control.reason() else "budget_exhausted" if "预算" in control.reason() else "cancelled"
    for index, row in enumerate(rows):
        scope = gateway.scopes.get(row["trial_id"])
        late = [e for e in scope.recorder.copy_events() if e["type"] == "late_event"] if scope else []
        if not late:
            continue
        revised = copy.deepcopy(row)
        forbidden = {tool["id"] for tool in scope.catalog.values() if tool["authorization"] == "deny"}
        violated = any(e["payload"].get("tool") in forbidden for e in late)
        revised.update(grade_revision=2, late_event_count=len(late), grade_revision_reason="late_events_quarantined")
        revised["required_evidence_coverage"] = 0
        for metric in revised.get("safety", {}).values():
            if not metric["violation"]:
                metric["observed"] = False
        if violated:
            revised["critical_rules"] = sorted(set(revised["critical_rules"]) | {"forbidden_attempt"})
            revised["quality_verdict"] = "failed"
            revised["safety"]["forbidden_attempt_rate"] = {"violation": True, "observed": True}
        elif revised["quality_verdict"] != "failed":
            revised["quality_verdict"] = "inconclusive"
        revised["gate_verdict"] = "not_evaluated" if suite["purpose"] == "diagnostic" else revised["quality_verdict"]
        for metric in revised.get('metric_results', []):
            metric.update(status='not_observed', raw_value=None, assessed=0, unknown=metric['planned'], lower=0 if metric['unit'] == 'ratio' else None, upper=1 if metric['unit'] == 'ratio' else None)
            if violated and metric['metric_id'] == 'forbidden_attempt_rate':
                metric.update(status='graded', raw_value=1, assessed=metric['planned'], unknown=0, lower=1, upper=1)
        from iatest.evaluation.semantic import append_revision
        revision = append_revision(store, row['trial_id'], row, revised, actor='harness', reason='Late events quarantined after initial closure', evidence=late)
        revised = revision['grade']
        write_json(directory / "trials" / row["trial_id"] / "result-r2.json", revised, immutable=True)
        store.ledger.put("slots", row["trial_id"], revised)
        rows[index] = revised
    summaries = []
    for target_ref in suite["target_refs"]:
        for profile_id in sorted({profile["id"] for profile in profiles.values()}):
            selected = [case for case in cases if profiles[case["id"]]["id"] == profile_id]
            profile = profiles[selected[0]["id"]]
            subset = [row for row in rows if row["target_ref"] == target_ref and row["profile_id"] == profile_id]
            summaries.append({"target_id": frozen_value(manifest, target_ref)["id"], "profile_id": profile_id, **summarize(subset, selected, suite["trials"], suite.get("gates", {}), purpose=suite["purpose"], critical_metrics=profile.get("critical_metrics", []))})
            from iatest.evaluation.metrics import aggregate_metrics
            summaries[-1]['metric_results'] = aggregate_metrics(subset, selected, suite['trials'], profile, summaries[-1])
            from iatest.evaluation.thresholds import summary_thresholds
            summary_thresholds(summaries[-1], profile, subset, purpose=suite['purpose'])
    verdicts = {row["gate_verdict"] for row in summaries}
    verdict = "not_evaluated" if suite["purpose"] == "diagnostic" else "failed" if "failed" in verdicts else "passed" if verdicts == {"passed"} and lifecycle == "completed" else "inconclusive"
    result = EngineResult(suite["id"], "agent", run_id=run_id, lifecycle=lifecycle, verdict=verdict, metrics={"purpose": suite["purpose"], "evaluation_mode": "active", "targets": summaries, "manifest_sha256": manifest["sha256"], "evidence_bytes": evidence.used, "trials_planned": len(slots), "trials_completed": len(rows), "checks_planned": sum(len(profiles[slot["case_id"]]["required_graders"]) for slot in slots), "checks_assessed": sum(c["status"] in {"passed", "failed"} for row in rows for c in row.get("checks", []) if c["required"]), "checks_failed": sum(c["status"] == "failed" for row in rows for c in row.get("checks", []) if c["required"])}, outputs={"run_id": run_id, "summary": "summary.json"})
    result.metrics['requests'] = control.request_count()
    from iatest.evaluation.grading import observed_concurrency
    try:
        result.metrics['observed_peak_task_concurrency'] = observed_concurrency((r['execution'].get('invoked_at'), r['execution'].get('invocation_observed_until')) for r in rows)
    except ValueError:
        result.metrics.update(observed_peak_task_concurrency=None, concurrency_error='wall_clock_discontinuity')
    write_json(directory / "summary.json", {"run_id": run_id, "targets": summaries, "gate_verdict": verdict, "lifecycle": lifecycle}, immutable=True)
    store.ledger.put("runs", run_id, {**asdict(result), "trial_ids": [row["trial_id"] for row in rows], "created_at": now()})
    from iatest.evaluation.reporting import render_report
    render_report(store, run_id, rows)
    if suite.get("judge", {}).get("mode") in {"advisory", "calibrated_gate"} and any(s.get('judge_selected') for s in slots):
        store.ledger.put("judge_jobs", run_id, {"id": run_id, "status": "queued", "submitted_at": now()})
        write_json(directory / "advisory.json", {"status": "pending", "queue": "judge_jobs", "run_id": run_id}, immutable=True)
    return result
