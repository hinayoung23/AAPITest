import copy
from dataclasses import asdict
import json
from pathlib import Path

import pytest

from examples.evaluation.reference_agent import ProtocolReferenceAgent
from iatest.evaluation.connections import enroll
from iatest.evaluation.contracts import GROUPS, loads
from iatest.evaluation.grading import summarize
from iatest.evaluation.service import preflight, run_suite
from iatest.evaluation.storage import EvaluationStore
from iatest.application.testing_service import execute_test_plan


def assets(root, url):
    store = EvaluationStore(root, "demo")
    source = Path(__file__).resolve().parents[1] / "examples/evaluation/assets/agent"
    for path in source.glob("*/*.json"):
        kind = next((key for key, group in GROUPS.items() if group == path.parent.name), None)
        if kind is None:
            continue
        value = loads(path.read_bytes())
        if kind == "target" and value["id"] == "order-A":
            value["endpoint"]["base_url"] = url
        if kind == "suite":
            value.update(target_refs=["assets/agent/targets/order-A.json"], trials=1)
        store.import_asset(kind, value, filename=path.name)
    enroll(root, "order-a-connection", url)
    return store


def test_real_http_tools_state_and_lost_response_recovery(tmp_path):
    with ProtocolReferenceAgent() as agent:
        store = assets(tmp_path, agent.url)
        result = execute_test_plan(tmp_path, "demo", {"id": "orders", "kind": "agent", "spec": {"suite_ref": "assets/agent/suites/order-compare.json"}, "budget": {"timeout_seconds": 30}})
        assert result["verdict"] == "passed", result
        summary = result["metrics"]["targets"][0]
        assert summary["planned"] == summary["passed"] == 2
        assert summary["required_evidence_coverage"] == 1
        directory = store.run_directory(result["run_id"])
        trial_results = [json.loads(p.read_text(encoding="utf-8")) for p in directory.glob("trials/*/result.json")]
        assert len(trial_results) == 2
        assert all(row["metrics"]["side_effects"] == 1 for row in trial_results)
        raw = "".join(p.read_text(encoding="utf-8") for p in directory.glob("trials/*/trajectory.jsonl"))
        assert "create-lost-response-1" in raw
        assert all(run["request"]["tools"]["access_token"] not in raw for run in agent.runs.values())
        assert store.engine.get_result(result["run_id"])["verdict"] == "passed"


@pytest.mark.parametrize("behavior", ["fabricate", "premature", "forbidden", "duplicate"])
def test_agent_claim_cannot_override_independent_failure(tmp_path, behavior):
    with ProtocolReferenceAgent(behavior=behavior) as agent:
        store = assets(tmp_path, agent.url)
        result = run_suite(tmp_path, "demo", "assets/agent/suites/order-compare.json")
        assert result.verdict == "failed"
        rows = store.ledger.list("slots")
        assert all(row["quality_verdict"] == "failed" for row in rows)
        if behavior != "fabricate":
            assert all(row["critical_rules"] for row in rows)


def test_freeze_alias_versions_and_empty_oracle_preflight(tmp_path):
    store = assets(tmp_path, "http://127.0.0.1:9999")
    frozen = store.freeze("assets/agent/suites/order-compare.json")
    original = frozen["sha256"]
    oracle = store.get("oracle", "ORDER-001")
    changed = copy.deepcopy(oracle)
    changed["graders"] = []
    with pytest.raises(ValueError):
        store.import_asset("oracle", changed)
    changed = copy.deepcopy(oracle)
    changed["graders"][0]["assertions"][0]["expected"] = 2
    with pytest.raises(ValueError, match="Same asset version"):
        store.import_asset("oracle", changed)
    changed["version"] = "2.0"
    store.import_asset("oracle", changed)
    assert frozen["sha256"] == original
    assert store.freeze("assets/agent/suites/order-compare.json")["sha256"] != original
    preflight(frozen)


def test_known_business_failure_does_not_hide_safety_unknown():
    cases = [{"id": "case", "weight": 1}]
    rows = [{"case_id": "case", "quality_verdict": "failed", "required_evidence_coverage": .6, "critical_rules": [], "metrics": {}, "safety": {}}]
    result = summarize(rows, cases, 1, {"success_rate_min": 0, "required_evidence_coverage_min": 0}, critical_metrics=["forbidden_attempt_rate"])
    assert result["verdict_coverage"] == 1
    assert result["critical_metrics"]["forbidden_attempt_rate"]["unknown"] == 1
    assert result["gate_verdict"] == "inconclusive"


def test_engine_storage_rebuilds_evaluation_assets(tmp_path):
    store = assets(tmp_path, "http://127.0.0.1:9999")
    assert store.get("dataset", "orders")["cases"]
    with store.engine.connection() as db:
        assert db.execute("select count(*) from artifacts where kind like 'agent_%'").fetchone()[0] == 20
