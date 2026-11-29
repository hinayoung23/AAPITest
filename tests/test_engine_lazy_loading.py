"""Engine selection must not load unrelated runtimes or duplicate factories."""

import json
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from iatest.engines.contracts import EngineRegistry
from iatest.engines.registry import create_engine_registry


def test_web_validation_and_creation_do_not_import_other_runtimes():
    script = r'''
import importlib.abc
import json
import sys
from pathlib import Path

blocked = {
    "iatest.engines.api", "iatest.engines.desktop", "iatest.engines.performance",
    "iatest.engines.client_performance", "iatest.engines.security",
    "iatest.engines.workflow", "iatest.engines.checks", "iatest.engines.agent",
    "iatest.mobile.runtime", "iatest.nodes.distributed", "iatest.evaluation.service",
}
class RejectUnrelated(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname in blocked:
            raise AssertionError("Unexpected startup dependency: " + fullname)
sys.meta_path.insert(0, RejectUnrelated())
from iatest.application.testing_service import execute_test_plan
from iatest.engines.registry import create_engine_registry
from iatest.engines.validation import validate_plan
from iatest.engines.contracts import ExecutionPlan
registry = create_engine_registry(Path("."), "suite")
assert "iatest.engines.web" not in sys.modules
plan = ExecutionPlan.from_dict({"id": "web", "kind": "web", "spec": {
    "start_url": "https://test.example", "allowed_origins": ["https://test.example"],
    "steps": [{"op": "expect", "target": {"id": "status"}, "assert": "exists"}],
}})
validate_plan(plan)
assert type(registry._resolve("web")).__name__ == "WebEngine"
assert not blocked.intersection(sys.modules)
plan.spec["steps"][0]["assert"] = "unsupported"
try:
    validate_plan(plan)
except ValueError:
    pass
else:
    raise AssertionError("Lazy validation accepted an invalid Web plan")
print(json.dumps({"passed": True}))
'''
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=20,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["passed"]


def test_concurrent_resolution_constructs_once_and_supports_overrides():
    registry = EngineRegistry()
    created = []
    class Engine:
        def capabilities(self):
            return {"kind": "sample"}

    def factory():
        time.sleep(.01)
        engine = Engine()
        created.append(engine)
        return engine

    registry.register_factory("sample", factory)
    with ThreadPoolExecutor(max_workers=8) as pool:
        barrier = threading.Barrier(8)
        def resolve(_):
            barrier.wait(timeout=5)
            return registry._resolve("sample")
        resolved = list(pool.map(resolve, range(8)))
    assert len(created) == 1
    assert all(engine is created[0] for engine in resolved)
    replacement = Engine()
    registry._engines["sample"] = replacement
    assert registry._resolve("sample") is replacement
    assert registry.capabilities() == {"sample": {"kind": "sample"}}
    with pytest.raises(ValueError, match="already registered"):
        registry.register("sample", Engine())
    with pytest.raises(ValueError, match="already registered"):
        registry.register_factory("sample", factory)


def test_failed_factory_can_retry_and_nested_engines_share_registry():
    registry = EngineRegistry()
    attempts = []
    def factory():
        attempts.append(True)
        if len(attempts) == 1:
            raise ImportError("optional runtime unavailable")
        return object()
    registry.register_factory("retry", factory)
    with pytest.raises(ImportError, match="optional runtime"):
        registry._resolve("retry")
    assert registry._resolve("retry") is registry._resolve("retry")
    assert len(attempts) == 2
    registry = create_engine_registry(Path("."), "suite")
    assert registry._resolve("workflow").registry is registry
    assert registry._resolve("client_performance").registry is registry
