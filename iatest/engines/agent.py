from __future__ import annotations

from iatest.evaluation.service import run_suite


class AgentEvalEngine:
    def __init__(self, root, project):
        self.root, self.project = root, project

    def capabilities(self):
        return {"available": True, "kind": "agent", "adapters": ["http_standard", "http_mapping", "stdio"], "controlled_fixtures": ["shop.fixture_v1"], "reference_fixtures": ["facts.reference_v1", "documents.reference_v1", "conversation.reference_v1", "security.reference_v1"], "limits": {"trials": 10000, "concurrency": 32}, "semantic_gate": "requires_frozen_calibration_and_explicit_revision"}

    def execute(self, plan, context):
        from iatest.evaluation.snapshots import ACTIVE_MANIFESTS
        from iatest.evaluation.storage import EvaluationStore
        from iatest.evaluation.remote import project_budget, verify_bundle
        reference = plan.spec.get('suite_ref') or plan.spec['workload_ref']
        store = EvaluationStore(self.root, self.project)
        if plan.spec.get('bundle_id'):
            value = store.engine.get_artifact('agent_bundle', plan.spec['bundle_id'])
            if value['sha256'] != plan.spec['bundle_sha256']: raise ValueError('Remote evaluation bundle digest differs')
            frozen = verify_bundle(value)
        else:
            frozen = ACTIVE_MANIFESTS.get().get(reference) or store.freeze(reference)
        if 'workload_ref' in plan.spec:
            from iatest.evaluation.remote import workload_plan_budget
            frozen = workload_plan_budget(frozen, plan.budget)
            spec = frozen['assets'][reference]['value']
            if spec.get('distribution'):
                from iatest.evaluation.distributed import execute_distributed_workload
                return execute_distributed_workload(self.root, self.project, plan, context, frozen, session_id=plan.spec.get('session_id'))
            from iatest.evaluation.workload import run_workload
            from iatest.engines.contracts import EngineResult
            from iatest.evaluation.storage import read_json
            report = run_workload(self.root, self.project, reference, control=context.control, frozen=frozen)
            result = EngineResult(plan.id, 'agent', run_id=report['id'], lifecycle=report['lifecycle'], verdict=report['gate_verdict'], metrics={'workload': report, 'requests': report['http_requests']})
            if plan.spec.get('bundle_id'):
                directory = store.run_directory(report['id'], operation=True)
                result.outputs = {'workload_report': {'sensitive': False, 'manifest_sha256': frozen['sha256'], 'report': report, 'samples': [read_json(p) for p in sorted((directory / 'samples').glob('*.json'))]}}
            return result
        frozen = project_budget(frozen, plan.budget, context.control)
        result = run_suite(self.root, self.project, reference, context.control, frozen=frozen, max_evidence_bytes=plan.budget.get("max_evidence_bytes"))
        result.plan_id = plan.id
        if plan.spec.get('bundle_id'):
            from iatest.evaluation.storage import read_json
            report = read_json(store.run_directory(result.run_id) / 'report.json', 67108864)
            result.outputs = {'evaluation_report': {'sensitive': False, 'manifest_sha256': report.get('manifest_sha256', result.metrics['manifest_sha256']), 'report': report}}
        return result
