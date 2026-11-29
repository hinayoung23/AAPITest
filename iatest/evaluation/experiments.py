"""Reproducible candidate runs against a protected baseline."""
from iatest.evaluation.contracts import digest
from iatest.evaluation.reporting import compare, comparison_contract, select_report
from iatest.evaluation.service import run_suite, runtime_metadata
from iatest.evaluation.storage import EvaluationStore, read_json


def run_experiment(root, project, reference, control=None, *, candidate_run_id=None, gateway_factory=None):
    store = EvaluationStore(root, project)
    _, experiment = store.resolve(reference)
    # One experiment owns its in-flight candidate across retries and process exits.
    with store.ledger.lease('experiment:' + experiment['id']):
        return _run_experiment(store, experiment, control, candidate_run_id, gateway_factory)


def _run_experiment(store, experiment, control, candidate_run_id, gateway_factory):
    root, project = store.root, store.project
    baseline = experiment["baseline_run_id"]
    old = read_json(store.run_directory(baseline) / "manifest.json", 67108864)
    if old["sha256"] != experiment["baseline_manifest_sha256"]:
        raise ValueError("Experiment baseline manifest differs")
    baseline_revision = str(experiment['baseline_grade_revision'])
    candidate_revision = str(experiment.get('candidate_grade_revision', experiment['baseline_grade_revision']))
    report = select_report(store, baseline, revision=baseline_revision)
    if {r.get("grade_revision", 1) for r in report["trials"]} != {experiment["baseline_grade_revision"]}:
        raise ValueError("Experiment baseline grade revision differs")
    frozen = store.freeze(experiment["suite_ref"])
    if comparison_contract(old) != comparison_contract(frozen):
        raise ValueError("Experiment candidate changes evaluation conditions")
    binding = digest({'experiment': experiment, 'conditions': comparison_contract(frozen), 'implementation': runtime_metadata()})
    pending = store.ledger.get('experiment_pending', experiment['id'], {})
    if pending and pending.get('binding') != binding and not (candidate_run_id or experiment.get('candidate_run_id')):
        raise ValueError('Pending experiment conditions changed; explicitly select a candidate instead of invoking again')
    candidate = candidate_run_id or experiment.get('candidate_run_id') or pending.get('candidate_run_id')
    if not candidate:
        if any(old.get(key) != value for key, value in runtime_metadata().items()):
            raise ValueError('Framework or collector implementations differ; refusing to spend a candidate run')
        # Persist the run identity before invoking: an interrupted dispatch may never
        # be replaced by another paid target invocation on an experiment retry.
        import uuid
        candidate = 'eval-' + uuid.uuid4().hex[:24]
        pending = {'id': experiment['id'], 'binding': binding, 'candidate_run_id': candidate, 'baseline_revision': baseline_revision, 'candidate_revision': candidate_revision, 'state': 'invoking'}
        store.ledger.put('experiment_pending', experiment['id'], pending)
        result = run_suite(root, project, experiment["suite_ref"], control, frozen=frozen, run_id=candidate)
        store.engine.save_result(result)
    elif not (store.run_directory(candidate) / 'report.json').exists():
        raise ValueError('Candidate ' + candidate + ' is unfinished; recover-run must reconcile it without replaying the target')
    pending = {**pending, 'id': experiment['id'], 'binding': binding, 'candidate_run_id': candidate, 'baseline_revision': baseline_revision, 'candidate_revision': candidate_revision, 'state': 'grading'}
    store.ledger.put('experiment_pending', experiment['id'], pending)
    try:
        if int(candidate_revision) == 2 and report.get('judge_bindings'):
            try:
                select_report(store, candidate, revision=candidate_revision)
            except FileNotFoundError:
                from iatest.evaluation.semantic import judge_run
                judge_run(root, project, candidate, gateway_factory=gateway_factory, revision=candidate_revision)
        comparison = compare(root, project, baseline, candidate, baseline_revision=baseline_revision, candidate_revision=candidate_revision)
    except Exception as exc:
        store.ledger.put('experiment_pending', experiment['id'], {**pending, 'state': 'pending', 'reason': str(exc)})
        raise ValueError('Candidate ' + candidate + ' needs the explicitly selected compatible grade revision; reuse this run after judging/review instead of invoking it again: ' + str(exc)) from exc
    comparison["experiment_id"] = experiment["id"]
    store.ledger.put("experiments", comparison["id"], comparison)
    store.ledger.put('experiment_pending', experiment['id'], {**pending, 'state': 'completed', 'comparison_id': comparison['id']})
    return comparison
