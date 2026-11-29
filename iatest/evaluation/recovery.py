"""Explicit remote reconciliation. Never re-submit a recorded invocation."""
from __future__ import annotations

from iatest.evaluation.adapters import AgentHTTP, TERMINAL, path_segment
from iatest.evaluation.service import frozen_value
from iatest.evaluation.storage import EvaluationStore, read_json, now
from iatest.execution.control import RunControl


def reconcile_workload(root, project, session_id, *, cancel=False, actor='operator', reason='Explicit remote resource reconciliation'):
    from iatest.evaluation.workload import workload_report
    from iatest.evaluation.workload_reports import revise_workload_resources, TERMINAL
    store = EvaluationStore(root, project)
    state = store.ledger.get('workloads', session_id)
    if not state: raise ValueError('Unknown workload session')
    results = []
    for permit in store.ledger.permits():
        if permit['scope'] != session_id: continue
        try: results.append(reconcile(root, project, permit['id'], cancel=cancel))
        except Exception as exc:
            results.append({'trial_id': permit['id'], 'resource_status': 'pending_reconciliation', 'error': str(exc)})
    report = workload_report(store, session_id)
    if state['lifecycle'] in TERMINAL:
        report = revise_workload_resources(store, session_id, actor=actor, reason=reason)
    return {'session_id': session_id, 'reconciliations': results, 'report': report}


def reconcile(root, project, trial_id, *, cancel=False, _ancestors=()):
    if trial_id in _ancestors or len(_ancestors) >= 32: raise ValueError('Invalid or cyclic resource parent chain')
    store = EvaluationStore(root, project)
    slot = store.ledger.get("slots", trial_id)
    if not slot:
        if store.ledger.get('judge_workers', trial_id):
            from iatest.evaluation.stdio import reconcile_process
            result = reconcile_process(store, trial_id, cancel=cancel)
            worker = store.ledger.get('judge_workers', trial_id)
            store.ledger.put('judge_workers', trial_id, {**worker, 'resource_status': result['resource_status']})
            return result
        raise ValueError("Unknown trial")
    for permit in store.ledger.permits():
        if permit['body'].get('parent_trial_id') != trial_id: continue
        child = store.ledger.get('slots', permit['id'])
        if not child or child.get('parent_trial_id') != trial_id: continue
        try: reconcile(root, project, permit['id'], cancel=cancel, _ancestors=(*_ancestors, trial_id))
        except Exception: pass  # Retained child permits keep the parent unknown.
    directory = store.run_directory(slot["run_id"])
    path = directory / "manifest.json"
    manifest = read_json(path if path.exists() else directory / "frozen-assets.json", 67108864)
    target = frozen_value(manifest, slot["target_ref"])
    if target['adapter'] == 'stdio':
        from iatest.evaluation.stdio import reconcile_process
        return reconcile_process(store, trial_id, cancel=cancel)
    if target["adapter"] != "http_standard" and target.get('mapping', {}).get('mode') != 'async':
        raise ValueError("Mapped targets without request lookup need external operator confirmation; remote permit remains held")
    adapter = AgentHTTP(root, project, target, RunControl(timeout_seconds=15, max_requests=10))
    try:
        adapter.capabilities()
        handle = store.ledger.get("remote_handles", trial_id, slot)
        if not handle.get("request_id") or not handle.get("session_id"):
            raise ValueError("No durable remote request handle; operator reconciliation is required")
        adapter.request = {"trial_id": trial_id, "session_id": handle["session_id"], "request_id": handle["request_id"]}
        adapter.accepted_request_ids = set(handle.get("accepted_request_ids", [handle["request_id"]]))
        adapter.current_request_id = adapter.last_dispatched_request_id = handle['request_id']
        adapter.remote_session = handle.get('remote_session_id')
        adapter.dispatched = True
        if adapter.async_mapping:
            if not handle.get('remote_run_id') and not adapter.caps.get('request_lookup'):
                raise ValueError('Mapped target has no request lookup; refusing to replay POST')
            adapter.async_mapping.run_id = handle.get('remote_run_id')
            row = adapter.async_mapping.call('status' if handle.get('remote_run_id') else 'lookup')
        elif handle.get("remote_run_id"):
            row = adapter.http("GET", adapter.api + "/runs/" + path_segment(handle["remote_run_id"]))
        elif adapter.caps.get("request_lookup"):
            row = adapter.http("GET", adapter.api + "/requests/" + path_segment(handle["request_id"]))
        else:
            raise ValueError("Target has no request lookup; refusing to replay POST")
        if row["status_code"] != 200:
            store.ledger.release_permit(trial_id,confirmed=False)
            return {"trial_id": trial_id, "resource_status": "pending_reconciliation", "lookup_status": row["status_code"]}
        snapshot = adapter.async_mapping.accept(row) if adapter.async_mapping else adapter.accept(row["json"])
        stopped = snapshot["status"] in TERMINAL or (cancel and adapter.cancel())
        cleanup_error = None
        if stopped:
            try: adapter.cleanup_session()
            except Exception as exc:
                from iatest.evaluation.control import classify_error
                from iatest.core.redaction import redact
                cleanup_error=redact(classify_error(exc,phase='cleanup'))
        children = sum(p['body'].get('parent_trial_id') == trial_id for p in store.ledger.permits())
        released = stopped and cleanup_error is None and not children
        store.ledger.release_permit(trial_id, confirmed=released)
        result = {"trial_id": trial_id, "resource_status": "released" if released else "cleanup_failed" if cleanup_error else "pending_reconciliation", "pending_child_resources": children, "remote_status": (adapter.snapshot or snapshot)["status"], "reconciled_at": now(), "original_grade_unchanged": True}
        if cleanup_error: result['cleanup_error']=cleanup_error
        store.ledger.put("reconciliations", trial_id, result)
        return result
    finally:
        adapter.close()


def recover_run(root, project, run_id):
    """Seal a crashed run from existing facts; never replay its public inputs."""
    from iatest.engines.contracts import EngineResult
    from iatest.evaluation.contracts import loads
    from iatest.evaluation.grading import grade, summarize
    from iatest.evaluation.service import preflight
    from iatest.evaluation.storage import write_json
    from iatest.evaluation.tool_gateway import OrderShop
    from iatest.evaluation.reporting import render_report
    store = EvaluationStore(root, project)
    directory = store.run_directory(run_id)
    if (directory / "summary.json").exists():
        from iatest.evaluation.trial_outcomes import sealed_trial_result
        with store.ledger.lease('run:'+run_id):
            manifest = read_json(directory/'manifest.json',67108864)
            rows = []
            for slot in manifest['slots']:
                current = store.ledger.fact('slots',slot['trial_id']) or slot
                row = sealed_trial_result(directory/'trials'/slot['trial_id'],current)
                if row:
                    store.ledger.put('slots',slot['trial_id'],row)
                    store.ledger.release_permit(slot['trial_id'],confirmed=row['resource_status']=='released')
                    rows.append(row)
            summary = read_json(directory/'summary.json')
            if len(rows)==len(manifest['slots']) and not (directory/'report.json').exists():render_report(store,run_id,rows)
        return {"run_id": run_id, "already_sealed": True, "summary": summary, 'indices_repaired':len(rows)}
    manifest = read_json(directory / "manifest.json", 67108864)
    suite, cases, profiles = preflight(manifest)
    rows = []
    with store.ledger.lease("run:" + run_id):
        for slot in manifest["slots"]:
            trial = directory / "trials" / slot["trial_id"]
            if (trial / "result.json").exists():
                revisions = sorted(trial.glob("result-r*.json"))
                row = read_json(revisions[-1] if revisions else trial / "result.json")
                store.ledger.release_permit(slot['trial_id'],confirmed=row['resource_status']=='released')
            else:
                from iatest.evaluation.trial_outcomes import retained_trial
                row, _ = retained_trial(store,slot)
                previous_grade = {key:row[key] for key in ('quality_verdict','gate_verdict','checks','critical_rules','safety','scores','required_evidence_coverage') if key in row}
                row['gate_blockers'] = sorted(set(row.get('gate_blockers', [])) | {'recovered_incomplete_trial'})
                handle = store.ledger.fact('remote_handles',slot['trial_id']) or store.ledger.get("remote_handles", slot["trial_id"])
                local_launch = store.ledger.fact('process_handles', slot['trial_id']) or store.ledger.fact('launch_intents', slot['trial_id'])
                stopped = False
                if handle or local_launch:
                    try:
                        stopped = reconcile(root, project, slot["trial_id"], cancel=True)["resource_status"] == "released"
                    except Exception:
                        pass
                events = []
                if (trial / "trajectory.jsonl").exists():
                    from iatest.core.sandbox import read_file
                    for line in read_file(trial / "trajectory.jsonl", 2097152).splitlines():
                        try:
                            events.append(loads(line))
                        except ValueError:
                            break
                case = next(c for c in cases if c["id"] == slot["case_id"])
                state = None
                shop_path = store.ledger.directory / "shops" / run_id / (slot["trial_id"] + ".sqlite")
                if stopped and shop_path.exists() and case.get("fixture_ref"):
                    state = OrderShop(shop_path, frozen_value(manifest, case["fixture_ref"])).snapshot()
                snapshot = read_json(trial / "snapshot.json") if (trial / "snapshot.json").exists() else None
                oracle = frozen_value(manifest, case["oracle_ref"]) if case.get("oracle_ref") else None
                closed = stopped and any(e.get("type") == "tool_trace.closed" and e.get("authority") == "gateway_observed" for e in events)
                row.update(grade(oracle, profiles[case["id"]], snapshot, state, events, trace_complete=closed, state_complete=state is not None, purpose=suite["purpose"]))
                if previous_grade.get('quality_verdict') == 'failed': row.update(previous_grade)
                if row["quality_verdict"] == "passed":
                    row.update(quality_verdict="inconclusive", gate_verdict="not_evaluated" if suite["purpose"] == "diagnostic" else "inconclusive")
                row["resource_status"] = "released" if stopped or not (handle or local_launch) else "pending_reconciliation"
                if not handle and not local_launch:
                    store.ledger.release_permit(slot["trial_id"], confirmed=True)
                write_json(trial / "result.json", row, immutable=True)
            store.ledger.put("slots", slot["trial_id"], row)
            rows.append(row)
        summaries = []
        for target_ref in suite["target_refs"]:
            for profile_id in sorted({p["id"] for p in profiles.values()}):
                chosen = [case for case in cases if profiles[case["id"]]["id"] == profile_id]
                subset = [r for r in rows if r["target_ref"] == target_ref and r["profile_id"] == profile_id]
                summaries.append({"target_id": frozen_value(manifest, target_ref)["id"], "profile_id": profile_id, **summarize(subset, chosen, suite["trials"], suite.get("gates", {}), purpose=suite["purpose"], critical_metrics=profiles[chosen[0]["id"]].get("critical_metrics", []))})
                from iatest.evaluation.metrics import aggregate_metrics
                from iatest.evaluation.thresholds import summary_thresholds
                profile = profiles[chosen[0]['id']]
                summaries[-1]['metric_results'] = aggregate_metrics(subset,chosen,suite['trials'],profile,summaries[-1])
                summary_thresholds(summaries[-1],profile,subset,purpose=suite['purpose'])
        verdict = "not_evaluated" if suite["purpose"] == "diagnostic" else "failed" if any(s["gate_verdict"] == "failed" for s in summaries) else "inconclusive"
        summary = {"run_id": run_id, "lifecycle": "interrupted", "gate_verdict": verdict, "targets": summaries}
        write_json(directory / "summary.json", summary, immutable=True)
        render_report(store, run_id, rows)
        result = EngineResult(suite["id"], "agent", run_id=run_id, lifecycle="interrupted", verdict=verdict, metrics={"targets": summaries, "recovered_without_replay": True, "manifest_sha256": manifest["sha256"]})
        store.engine.save_result(result)
        from dataclasses import asdict
        store.ledger.put("runs", run_id, {**asdict(result), "trial_ids": [row["trial_id"] for row in rows], "created_at": now()})
        return summary
