from importlib import import_module
from pathlib import Path

from iatest.engines.contracts import EngineRegistry

_ENGINES = {
    "api": ("iatest.engines.api", "APIEngine"),
    "web": ("iatest.engines.web", "WebEngine"),
    "desktop": ("iatest.engines.desktop", "DesktopEngine"),
    "performance": ("iatest.engines.performance", "PerformanceEngine"),
    "client_performance": ("iatest.engines.client_performance", "ClientPerformanceEngine"),
    "remote": ("iatest.nodes.distributed", "RemoteEngine"),
    "security": ("iatest.engines.security", "SecurityEngine"),
    "android": ("iatest.mobile.runtime", "MobileEngine"),
    "ios": ("iatest.mobile.runtime", "MobileEngine"),
    "workflow": ("iatest.engines.workflow", "WorkflowEngine"),
    "agent": ("iatest.engines.agent", "AgentEvalEngine"),
    **{kind: ("iatest.engines.checks", "ChecksEngine") for kind in ("data", "protocol", "accessibility")},
}


def create_engine_registry(root: Path, project: str) -> EngineRegistry:
    registry = EngineRegistry()
    def create(kind):
        module, name = _ENGINES[kind]
        engine = getattr(import_module(module), name)
        extra = (
            (registry,) if kind in {"workflow", "client_performance"}
            else (kind,) if kind in {"android", "ios", "data", "protocol", "accessibility"}
            else ()
        )
        return engine(root, project, *extra)

    for kind in _ENGINES:
        registry.register_factory(kind, lambda kind=kind: create(kind))
    return registry
