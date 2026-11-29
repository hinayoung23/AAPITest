from importlib import import_module

from iatest.engines.contracts import ExecutionPlan

_VALIDATORS = {
    "api": ("iatest.engines.api", "validate_api"),
    "web": ("iatest.engines.web", "validate_web"),
    "desktop": ("iatest.engines.desktop", "validate_desktop"),
    "performance": ("iatest.engines.performance", "validate_performance"),
    "client_performance": ("iatest.engines.client_performance", "validate_client"),
    "remote": ("iatest.nodes.distributed", "validate_remote"),
    "security": ("iatest.engines.security", "validate_security"),
    "workflow": ("iatest.engines.workflow", "validate_workflow"),
    "android": ("iatest.mobile.contracts", "validate_mobile_plan"),
    "ios": ("iatest.mobile.contracts", "validate_mobile_plan"),
    "agent": ("iatest.evaluation.service", "validate_agent_plan"),
    **{kind: ("iatest.engines.checks", "validate_checks") for kind in ("data", "protocol", "accessibility")},
}


def validate_plan(plan: ExecutionPlan):
    if plan.preparation:
        from iatest.engines.http import validate
        from iatest.mobile.delivery import PREPARATION_SCHEMA

        validate(
            plan.preparation,
            {
                "type": "object",
                "additionalProperties": False,
                "required": ["app"],
                "properties": {"app": PREPARATION_SCHEMA},
            },
        )
        if (
            plan.kind in {"android", "ios"}
            and plan.spec.get("profile") != plan.preparation["app"]["profile"]
        ):
            raise ValueError(
                "Preparation and UI execution must select the same device profile"
            )
    if plan.data_generation or plan.input_env:
        from iatest.engines.data import materialize

        plan, _, _ = materialize(plan, preview=True)
    module, name = _VALIDATORS[plan.kind]
    getattr(import_module(module), name)(plan)
    if "allowed_origins" in plan.spec:
        from iatest.core.sandbox import origin

        for allowed in plan.spec["allowed_origins"]:
            origin(allowed)
