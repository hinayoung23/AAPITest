"""External evaluation CLI; legacy `agent-eval` remains independent."""
from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from importlib.resources import files
import json

import typer
from typer.core import TyperGroup

from iatest.evaluation.contracts import GROUPS
from iatest.evaluation.storage import EvaluationStore, read_json

class EvaluationGroup(TyperGroup):
    def invoke(self, context):
        try:
            return super().invoke(context)
        except typer.Exit:
            raise
        except KeyboardInterrupt as exc:
            raise typer.Exit(130) from exc
        except (ValueError, OSError, RuntimeError) as exc:
            emit({'lifecycle':'environment_error','error':str(exc)})
            raise typer.Exit(3) from exc


app = typer.Typer(help="外部 Agent 评测、AI 评测资产、来源更新与长时负载", no_args_is_help=True, cls=EvaluationGroup)


@app.command('schemas')
def schemas():
    from iatest.evaluation.runtime_contracts import schema_catalog
    emit(schema_catalog())


@app.command('rollback')
def rollback(release_id: str, project: str = 'default'):
    from iatest.evaluation.releases import rollback as restore
    store = workspace(project)
    emit(restore(store.root, project, release_id))


@app.command('rebuild-index')
def rebuild_index(project: str = 'default'):
    emit(workspace(project).ledger.rebuild())


def workspace(project):
    from iatest.core.env import load_dotenv
    from iatest.core.paths import project_root
    root = project_root(Path.cwd())
    load_dotenv(root)
    return EvaluationStore(root, project)


def emit(value):
    typer.echo(json.dumps(value, ensure_ascii=False, indent=2))


def asset_reference(kind, reference):
    return reference if reference.startswith("assets/agent/") else "assets/agent/" + GROUPS[kind] + "/" + reference + ".json"


def exit_code(value):
    if value.get("lifecycle") == "cancelled":
        return 130
    verdict = value.get("gate_verdict", value.get("verdict"))
    if verdict == "failed":
        return 1
    if verdict in {"inconclusive", "not_evaluated"}:
        return 2
    return 0 if verdict == "passed" else 3


def initialize(store):
    result = []
    source = files("iatest.evaluation").joinpath("seeds")
    for kind, group in GROUPS.items():
        directory = source.joinpath(group)
        if not directory.is_dir():
            continue
        for path in sorted(directory.iterdir(), key=lambda p: p.name):
            if path.name.endswith(".json"):
                from iatest.evaluation.contracts import loads
                value = loads(path.read_bytes())
                if store.asset_path(kind, value["id"]).exists():
                    result.append({"id": value["id"], "status": "preserved_existing"})
                else:
                    result.append(store.import_asset(kind, value, filename=path.name))
    return result


def first_research(store):
    from iatest.evaluation.sources import refresh_template
    from iatest.core.config import load_config
    from iatest.ai.llm_config import resolve_llm_role, is_llm_configured
    if (prior := store.ledger.get("bootstrap", "standards")) and prior.get('state') in {'validated', 'activated', 'no_metric_change'}:
        return
    config = load_config(store.root)
    role = config["evaluation"]["roles"]["standards_researcher"]
    model = resolve_llm_role(config.get("llm", {}), role)
    if not model.get("enabled") or not is_llm_configured(model):
        store.ledger.put("bootstrap_status", "standards", {"state": "pending_model_configuration", "freshness": "seed_sources_only"})
        return
    try:
        result = refresh_template(store.root, store.project, "assets/agent/metric-templates/agent-core-v1.json", discover=True, activate=True)
        store.ledger.put("bootstrap", "standards", result)
    except Exception as exc:
        store.ledger.put("bootstrap_status", "standards", {"state": "validation_failed", "error": type(exc).__name__, "freshness": "seed_sources_only"})


@app.command("init")
def init(project: str = "default", offline: bool = False):
    store = workspace(project)
    emit(initialize(store))
    if not offline:
        first_research(store)


@app.command("connection-enroll")
def connection_enroll(name: str, url: str, credential_env: str = "", purpose: str = "agent_target", allow_http: bool = False, project: str = "default"):
    from iatest.evaluation.connections import enroll
    emit(enroll(workspace(project).root, name, url, credential_env, purpose=purpose, allow_http=allow_http))


@app.command("import")
def import_asset(kind: str, path: Path, project: str = "default", candidate_only: bool = False):
    emit(workspace(project).import_asset(kind, read_json(path), filename=path.name, activate=not candidate_only))


@app.command("assets")
def assets(kind: str = "suite", project: str = "default"):
    emit(workspace(project).list(kind))


@app.command("dataset-preview")
def dataset_preview(path: Path, dataset_id: str, version: str, project: str = "default", defaults: Path | None = None, mapping: Path | None = None):
    from iatest.evaluation.importing import preview
    from iatest.core.sandbox import read_file
    store = workspace(project)
    # Preserve binary XLSX input while using the same bounded reader for tabular files.
    with path.open("rb") as handle:
        raw = handle.read(2097153)
    emit(preview(store.root, project, raw, path.name, dataset_id, version, defaults=read_json(defaults) if defaults else None, mapping=read_json(mapping) if mapping else None))


@app.command("dataset-commit")
def dataset_commit(batch_id: str, project: str = "default"):
    from iatest.evaluation.importing import commit
    store = workspace(project)
    emit(commit(store.root, project, batch_id))


@app.command("preflight")
def preflight(reference: str, project: str = "default"):
    from iatest.evaluation.service import preflight as check
    frozen = workspace(project).freeze(asset_reference("suite", reference))
    suite, cases, profiles = check(frozen)
    emit({"valid": True, "suite_id": suite["id"], "case_count": len(cases), "manifest_sha256": frozen["sha256"]})


@app.command("run")
def run(reference: str, project: str = "default", offline: bool = False):
    from iatest.evaluation.service import run_suite
    from iatest.execution.control import RunControl, handle_interrupt
    store = workspace(project)
    reference = asset_reference("suite", reference)
    if not offline:
        first_research(store)
    suite = store.resolve(reference)[1]
    control = RunControl(timeout_seconds=suite.get("run_budget", {}).get("timeout_seconds", 1800), max_requests=suite.get("run_budget", {}).get("max_requests", 10000))
    try:
        with handle_interrupt(control):
            result = run_suite(store.root, project, reference, control)
        store.engine.save_result(result)
        value = asdict(result)
        emit(value)
    except (ValueError, PermissionError, RuntimeError) as exc:
        emit({"lifecycle": "environment_error", "error": str(exc)})
        raise typer.Exit(3) from exc
    raise typer.Exit(exit_code(value))


@app.command("report")
def report(run_id: str, project: str = "default", format: str = "json", revision: str = "original", restricted: bool = False):
    store = workspace(project)
    directory = store.run_directory(run_id)
    if format not in {"json", "html"}: raise typer.BadParameter("format must be json or html")
    from iatest.evaluation.reporting import select_report
    value = select_report(store, run_id, revision=revision)
    if not restricted:
        from iatest.evaluation.report_views import public_report
        value = public_report(value)
    emit({"report": value, "html_path": str(directory / ("report.html" if revision == "original" else "report-" + revision + ".html"))})


@app.command("compare")
def compare(baseline: str, candidate: str, project: str = "default", baseline_target: str = "", candidate_target: str = "", revision: str = "original"):
    from iatest.evaluation.reporting import compare as compare_runs
    store = workspace(project)
    emit(compare_runs(store.root, project, baseline, candidate, baseline_target=baseline_target or None, candidate_target=candidate_target or None, revision=revision))


@app.command("trace-import")
def trace_import(path: Path, mapping: Path | None = None, project: str = "default"):
    from iatest.evaluation.reporting import import_trace
    from iatest.core.sandbox import read_file
    store = workspace(project)
    emit(import_trace(store.root, project, read_file(path, 4194304).encode(), mapping=read_json(mapping) if mapping else None))


@app.command("diagnose")
def diagnose(trace_id: str, oracle_ref: str = typer.Argument(''), profile_ref: str = typer.Argument(''), project: str = "default", profile: str = '', oracle: str = ''):
    from iatest.evaluation.reporting import diagnose as diagnose_trace
    store = workspace(project)
    chosen_profile = profile or profile_ref
    if not chosen_profile: raise typer.BadParameter('Provide --profile PROFILE_ID or a profile reference')
    value = diagnose_trace(store.root, project, trace_id, asset_reference('oracle', oracle or oracle_ref) if oracle or oracle_ref else None, asset_reference('profile', chosen_profile))
    emit(value)
    raise typer.Exit(2)


@app.command("research-refresh")
def research(reference: str = "assets/agent/metric-templates/agent-core-v1.json", activate: bool = False, project: str = "default", model_role: str = '', thinking: str = ''):
    from iatest.evaluation.sources import refresh_template
    store = workspace(project)
    if thinking and thinking not in {'enabled', 'disabled'}: raise typer.BadParameter('thinking must be enabled or disabled')
    emit(refresh_template(store.root, project, reference, discover=True, activate=activate, model_role=model_role or None, model_options={'thinking': {'type': thinking}} if thinking else None))


@app.command("generate")
def generate(reference: str = "assets/agent/generation-recipes/order-generation-v1.json", activate: bool = False, project: str = "default", thinking: str = ''):
    from iatest.evaluation.generation import generate_dataset
    store = workspace(project)
    if thinking and thinking not in {'enabled', 'disabled'}: raise typer.BadParameter('thinking must be enabled or disabled')
    emit(generate_dataset(store.root, project, reference, activate=activate, model_options={'thinking': {'type': thinking}} if thinking else None))


@app.command("activate")
def activate(operation_id: str, project: str = "default"):
    from iatest.evaluation.candidates import activate as select
    store = workspace(project)
    emit(select(store.root, project, operation_id))


@app.command("source-watch")
def source_watch(reference: str = "assets/agent/source-families/agent-families-v1.json", project: str = "default"):
    from iatest.evaluation.sources import watch_sources
    store = workspace(project)
    emit(watch_sources(store.root, project, reference))


@app.command('source-notify')
def source_notify(family: str, url: str, upstream_event_id: str, reference: str = 'assets/agent/source-families/agent-families-v1.json', project: str = 'default'):
    from iatest.evaluation.sources import notify_source
    store = workspace(project)
    emit(notify_source(store.root, project, reference, family, url, upstream_event_id))


@app.command("status")
def status(project: str = "default"):
    from iatest.evaluation.sources import source_status
    store = workspace(project)
    emit({"sources": source_status(store), "jobs": store.ledger.list("refresh_jobs"), "workers": store.ledger.list("workers"), "candidates": store.ledger.list("candidates"), "pending_events": store.ledger.events(), "remote_permits": store.ledger.permits(), "workloads": store.ledger.list("workloads"), "bootstrap": store.ledger.get("bootstrap", "standards", store.ledger.get("bootstrap_status", "standards"))})


@app.command("refresh-tick")
def refresh_tick(reference: str = "assets/agent/refresh-policies/agent-refresh-v1.json", project: str = "default"):
    from iatest.evaluation.refresh import tick
    store = workspace(project)
    emit(tick(store.root, project, reference))


@app.command("worker")
def worker(reference: str = "assets/agent/refresh-policies/agent-refresh-v1.json", project: str = "default"):
    from iatest.evaluation.refresh import worker as run_worker
    import threading
    store = workspace(project)
    try:
        run_worker(store.root, project, reference, stop=threading.Event())
    except KeyboardInterrupt:
        raise typer.Exit(130)


@app.command("workload-run")
def workload_run(reference: str, project: str = "default", resume: str = "", detach: bool = False):
    from iatest.evaluation.workload import run_workload
    store = workspace(project)
    reference = asset_reference("workload", reference)
    if not resume and store.resolve(reference)[1].get('distribution'):
        from iatest.evaluation.distributed import submit, execute_job
        queued = submit(store.root, project, reference, require_worker=detach)
        emit(queued)
        if not detach:
            job = store.ledger.get('distributed_jobs', queued['session_id'])
            value = asdict(execute_job(store.root, project, job))
            emit(value)
            raise typer.Exit(exit_code(value))
        return
    if detach:
        from iatest.evaluation.session_worker import submit_workload, request_resume
        if resume:
            request_resume(store, resume); emit({"session_id": resume, "status": "queued"})
        else:
            emit(submit_workload(store.root, project, reference))
        return
    from iatest.evaluation.session_worker import submit_workload
    queued = {"session_id": resume} if resume else submit_workload(store.root, project, reference, require_worker=False)
    emit(queued)
    value = run_workload(store.root, project, session_id=queued["session_id"])
    emit(value)
    raise typer.Exit(exit_code(value))


@app.command("workload-control")
def workload_control(session_id: str, action: str, project: str = "default"):
    from iatest.evaluation.workload import session_action
    store = workspace(project)
    if store.ledger.get('distributed_jobs', session_id):
        if action != 'cancel': raise typer.BadParameter('Distributed sessions support cancel and explicit reconcile; dispatched work is never replayed')
        store.ledger.put('distributed_commands', session_id, {'action': 'cancel'})
        emit({'session_id': session_id, 'requested': action}); return
    emit(session_action(store.root, project, session_id, action))


@app.command("reconcile")
def reconcile(trial_id: str, cancel: bool = False, project: str = "default"):
    from iatest.evaluation.recovery import reconcile as recover
    store = workspace(project)
    emit(recover(store.root, project, trial_id, cancel=cancel))


@app.command('resources')
def resources(project: str = 'default'):
    """Explain pending resource identities and the next reconciliation action."""
    from iatest.evaluation.resource_audit import audit_resources
    emit(audit_resources(workspace(project)))


@app.command("recover-run")
def recover_run(run_id: str, project: str = "default"):
    from iatest.evaluation.recovery import recover_run as seal
    store = workspace(project)
    emit(seal(store.root, project, run_id))


@app.command("workload-report")
def workload_report(session_id: str, project: str = "default", revision: str = 'original'):
    from iatest.evaluation.workload import workload_report as report
    store = workspace(project)
    if (state := store.ledger.get('distributed_workloads', session_id)) or (state := store.ledger.get('distributed_jobs', session_id)):
        if revision != 'original': raise typer.BadParameter('Distributed sessions expose their sealed original report; resource revisions select single-host sessions')
        value = {k: v for k, v in state.items() if k not in {'manifest', 'plan'}}
        path = store.run_directory(session_id, operation=True) / 'report.json'
        value = read_json(path, 67108864) if path.exists() else value
        emit(value); return value
    value = report(store, session_id, revision=revision)
    emit(value)
    return value


@app.command("experiment-run")
def experiment_run(reference: str, project: str = "default", candidate_run: str = ''):
    from iatest.evaluation.experiments import run_experiment
    store = workspace(project)
    emit(run_experiment(store.root, project, reference, candidate_run_id=candidate_run or None))


@app.command("analyze")
def analyze(run_id: str, project: str = "default", model_role: str = ''):
    from iatest.evaluation.ai import advisory
    store = workspace(project)
    emit(advisory(store.root, project, "report_analyst", {"run_id": run_id}, model_role=model_role or None))


@app.command("advise")
def advise(role: str, context: Path, project: str = "default"):
    from iatest.evaluation.ai import advisory
    store = workspace(project)
    emit(advisory(store.root, project, role, read_json(context)))


def _imports(kind):
    def command(path: Path, project: str = "default", candidate_only: bool = False):
        emit(workspace(project).import_asset(kind, read_json(path), filename=path.name, activate=not candidate_only))
    return command


groups = {}
for _name, _kind in {"target": "target", "oracle": "oracle", "dataset": "dataset", "suite": "suite", "workload": "workload", "refresh": "refresh_policy"}.items():
    _group = typer.Typer(no_args_is_help=True)
    _group.command("import")(_imports(_kind))
    app.add_typer(_group, name=_name)
    groups[_name] = _group
asset_app = typer.Typer(no_args_is_help=True)
app.add_typer(asset_app, name="asset")


@asset_app.command("import")
def asset_import(path: Path, type: str, project: str = "default", candidate_only: bool = False):
    import_asset(type, path, project, candidate_only)


@groups["target"].command("check")
def target_check(reference: str, project: str = "default"):
    from iatest.evaluation.design import inspect_target
    store = workspace(project)
    emit(inspect_target(store.root, project, asset_reference("target", reference)))


connection_app = typer.Typer(no_args_is_help=True)
app.add_typer(connection_app, name="connection")


@connection_app.command("enroll")
def connection_register(name: str, origin: str, credential_env: str = "", purpose: str = "agent_target", allow_http: bool = False, project: str = "default"):
    connection_enroll(name, origin, credential_env, purpose, allow_http, project)


runner_app = typer.Typer(no_args_is_help=True)
app.add_typer(runner_app, name="runner")


@runner_app.command("enroll")
def runner_enroll(name: str, configuration: Path, project: str = "default"):
    from iatest.evaluation.stdio import enroll_runner
    config = read_json(configuration)
    if set(config) - {"argv", "environment_refs", "isolation", "image", "network"}:
        raise ValueError("Unknown runner registration fields")
    emit(enroll_runner(workspace(project).root, name, **config))


trace_app = typer.Typer(no_args_is_help=True)
app.add_typer(trace_app, name="trace")
trace_app.command("import")(trace_import)
research_app = typer.Typer(no_args_is_help=True)
app.add_typer(research_app, name="research")


@research_app.command("bootstrap")
def research_bootstrap(target: str, output_template: str = "agent-core-v1", business_type: str = "answer", fixture: str = "", project: str = "default"):
    from iatest.evaluation.design import prepare_target
    store = workspace(project)
    emit(prepare_target(store.root, project, asset_reference("target", target), asset_reference("metric_template", output_template), business_type=business_type, fixture_ref=asset_reference("fixture", fixture) if fixture else None))


research_app.command("refresh")(research)


@groups["dataset"].command("generate")
def dataset_generate(recipe: str = "order-generation-v1", activate: bool = False, project: str = "default"):
    generate(asset_reference("generation_recipe", recipe), activate, project)


@groups['dataset'].command('init-domain')
def dataset_domain(domain: str, target: str, project: str = 'default'):
    from iatest.evaluation.domains import initialize_domain
    store = workspace(project)
    initialize(store)
    emit(initialize_domain(store, domain, asset_reference('target', target)))


@groups["dataset"].command("split")
def dataset_split(reference: str, version: str, seed: int = 42, project: str = "default"):
    from iatest.evaluation.dataset_governance import split_by_family, coverage_report
    store = workspace(project)
    _, value = store.resolve(asset_reference("dataset", reference))
    before = value["cases"]
    value.update(version=version, cases=split_by_family(before, seed=seed))
    emit({"candidate": store.import_asset("dataset", value, activate=False), "coverage": coverage_report(value["cases"], before)})


@groups["refresh"].command("run")
def refresh_run(reference: str, job: str = "", project: str = "default"):
    from iatest.evaluation.refresh import execute_job, tick
    store = workspace(project)
    reference = asset_reference("refresh_policy", reference)
    if not job:
        emit(tick(store.root, project, reference)); return
    policy = store.resolve(reference)[1]
    selected = next((j for j in policy["jobs"] if j["id"] == job), None)
    if selected is None: raise ValueError("Unknown refresh job")
    operation = store.operation("refresh_manual", {"policy_ref": reference, "job_id": job})
    with store.ledger.lease("refresh-resource:" + selected["kind"] + ":" + selected["resource_ref"]):
        emit(execute_job(store.root, project, selected, operation))


scheduler_app = typer.Typer(no_args_is_help=True)
app.add_typer(scheduler_app, name="scheduler")
scheduler_app.command("run")(worker)
groups["workload"].command("run")(workload_run)
groups["workload"].command("status")(workload_report)


@groups["workload"].command("stop")
def workload_stop(session_id: str, project: str = "default"):
    workload_control(session_id, "cancel", project)


@groups["workload"].command("wait")
def workload_wait(session_id: str, project: str = "default", poll_seconds: float = 2):
    import time
    store = workspace(project)
    while True:
        state = store.ledger.get('workloads', session_id) or store.ledger.get('distributed_workloads', session_id) or store.ledger.get('distributed_jobs', session_id)
        if not state: raise ValueError("Unknown workload session")
        if state.get('lifecycle', state.get('status')) not in {"queued", "running", "draining"}:
            report = workload_report(session_id, project)
            raise typer.Exit(exit_code(report))
        time.sleep(min(30, max(.1, poll_seconds)))


@groups['workload'].command('reconcile')
def workload_reconcile(session_id: str, cancel: bool = False, project: str = 'default', actor: str = 'operator', reason: str = 'Explicit remote resource reconciliation'):
    store = workspace(project)
    if store.ledger.get('workloads', session_id):
        from iatest.evaluation.recovery import reconcile_workload
        emit(reconcile_workload(store.root, project, session_id, cancel=cancel, actor=actor, reason=reason))
    else:
        from iatest.evaluation.distributed import reconcile
        emit(reconcile(store.root, project, session_id, cancel=cancel))


@groups['workload'].command('design')
def workload_design(dataset: str, target: str, budget: Path, objective: str, project: str = 'default'):
    from iatest.evaluation.design import design_workload
    store = workspace(project)
    emit(design_workload(store.root, project, asset_reference('dataset', dataset), asset_reference('target', target), budget=read_json(budget), objective=objective))


judge_app = typer.Typer(no_args_is_help=True)
app.add_typer(judge_app, name="judge")


@judge_app.command("run")
def judge_run(run_id: str, project: str = "default", workers: int | None = None, model_role: str = '', rubric: Path | None = None, max_model_calls: int | None = None, max_tokens: int | None = None, timeout_seconds: float | None = None):
    from iatest.evaluation.semantic import judge_run as execute
    store = workspace(project)
    budget = {key: value for key, value in {'max_model_calls': max_model_calls, 'max_tokens': max_tokens, 'timeout_seconds': timeout_seconds}.items() if value is not None}
    emit(execute(store.root, project, run_id, workers=workers, model_role=model_role or None, rubric_override=read_json(rubric) if rubric else None, budget=budget or None))


@judge_app.command("revisions")
def judge_revisions(trial_id: str, project: str = "default"):
    store = workspace(project)
    slot = store.ledger.get("slots", trial_id)
    if not slot: raise ValueError("Unknown trial")
    paths = (store.run_directory(slot["run_id"]) / "trials" / trial_id / "revisions").glob("*.json")
    emit([read_json(p, 4194304) for p in sorted(paths, key=lambda p: int(p.stem))])


@judge_app.command('calibrate')
def judge_calibrate(dataset: str, rubric: Path, project: str = 'default', minimum_agreement: float = .9, severe_miss_max: int = 0, model_role: str = '', allow_unmeasured_severe_misses: bool = False):
    from iatest.evaluation.semantic import calibrate_dataset
    store = workspace(project)
    emit(calibrate_dataset(store.root, project, asset_reference('dataset', dataset), read_json(rubric), minimum_agreement=minimum_agreement, severe_miss_max=severe_miss_max, model_role=model_role or None,
        coverage_policy={'require_severe_negative_coverage': not allow_unmeasured_severe_misses}))


@judge_app.command('review')
def judge_review(run_id: str, trial_id: str, judge_operation_id: str, assessment: Path, actor: str, reason: str, project: str = 'default'):
    from iatest.evaluation.semantic import review_trial
    store = workspace(project)
    emit(review_trial(store.root, project, run_id, trial_id, judge_operation_id, read_json(assessment), actor=actor, reason=reason))


history_app = typer.Typer(no_args_is_help=True)
app.add_typer(history_app, name='history')


@history_app.command('enroll')
def history_enroll(collector: str, key_env: str, implementation_sha256: str, project: str = 'default'):
    from iatest.evaluation.history import enroll_collector
    emit(enroll_collector(workspace(project).root, collector, key_env, implementation_sha256))


@history_app.command('export')
def history_export(run_id: str, trial_id: str, collector: str, output: Path, project: str = 'default'):
    from iatest.evaluation.history import export_receipt
    from iatest.evaluation.storage import write_json
    store = workspace(project)
    write_json(output, export_receipt(store.root, project, run_id, trial_id, collector), immutable=True)
    emit({'receipt_path': str(output)})


@history_app.command('evaluate')
def history_evaluate(receipt: Path, project: str = 'default', purpose: str = 'diagnostic', profile: str = ''):
    from iatest.evaluation.history import evaluate_receipt
    store = workspace(project)
    emit(evaluate_receipt(store.root, project, read_json(receipt, 16777216), purpose=purpose, profile_ref=asset_reference('profile', profile) if profile else None))
