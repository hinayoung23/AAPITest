"""Read-only reports, compatible comparisons and untrusted historical imports."""
from __future__ import annotations

import copy
from html import escape
import uuid

from iatest.core.files import atomic_write_text
from iatest.core.redaction import redact
from iatest.evaluation.contracts import canonical, digest, loads
from iatest.evaluation.grading import grade
from iatest.evaluation.storage import EvaluationStore, now, read_json, write_json


def render_report(store, run_id, trials=None):
    directory = store.run_directory(run_id)
    summary = read_json(directory / "summary.json")
    trials = trials if trials is not None else [read_json(path) for path in sorted((directory / "trials").glob("*/result.json"))]
    value = {"schema_version": 1, **summary, "trials": trials}
    write_json(directory / "report.json", value, immutable=True)
    from iatest.evaluation.report_views import report_sections
    html = '<!doctype html><meta charset="utf-8"><title>Agent evaluation</title><h1>Agent evaluation</h1>' + report_sections(value)
    atomic_write_text(directory / "report.html", html, private=True)
    return value


def comparison_contract(manifest):
    values = {}
    for ref, row in manifest["assets"].items():
        if row["kind"] == "target":
            continue
        value = copy.deepcopy(row["value"])
        if row["kind"] == "suite":
            for key in ("id", "version", "target_refs"):
                value.pop(key, None)
        values[ref] = value
    return digest(values)


def compare(root, project, baseline, candidate, *, baseline_target=None, candidate_target=None, seed=42, resamples=2000, revision='original', baseline_revision=None, candidate_revision=None):
    store = EvaluationStore(root, project)
    a, b = store.run_directory(baseline), store.run_directory(candidate)
    ma, mb = read_json(a / "manifest.json"), read_json(b / "manifest.json")
    if any(ma.get(key) != mb.get(key) for key in ("framework_version", "collector_versions", "implementation_sha256", 'metric_specs_sha256')):
        raise ValueError("Framework or collector implementations differ")
    if comparison_contract(ma) != comparison_contract(mb):
        raise ValueError("Runs differ in frozen cases, oracles, profiles, sources, repeat counts or gates")
    baseline_revision, candidate_revision = baseline_revision or revision, candidate_revision or revision
    ra, rb = select_report(store, baseline, revision=baseline_revision), select_report(store, candidate, revision=candidate_revision)
    revisions = [{r.get("grade_revision", 1) for r in value["trials"]} for value in (ra, rb)]
    if revisions[0] != revisions[1]:
        raise ValueError("Grade revisions differ")
    if ra.get('judge_bindings') != rb.get('judge_bindings'):
        raise ValueError('Selected judge rubric/model/view normalization differs')
    from iatest.evaluation.statistics import paired_comparison
    from iatest.evaluation.service import frozen_value
    suite = frozen_value(ma, ma["root_ref"])
    dataset = frozen_value(ma, suite["dataset_ref"])
    cases = [c for c in dataset["cases"] if c["id"] in set(suite.get("case_ids", [r["id"] for r in dataset["cases"]]))]
    paired = paired_comparison(ra["trials"], rb["trials"], cases, baseline_target=baseline_target, candidate_target=candidate_target, seed=seed, resamples=resamples)
    result = {"id": "compare-" + uuid.uuid4().hex[:20], "baseline_run_id": baseline, "run_id": candidate, "compatible": True, "baseline": ra["targets"], "candidate": rb["targets"], "created_at": now()}
    result.update(paired)
    result['selected_revisions'] = {'baseline': baseline_revision, 'candidate': candidate_revision}
    store.ledger.put("comparisons", result["id"], result)
    write_json(store.run_directory(result["id"], operation=True) / "result.json", result, immutable=True)
    return result


def import_trace(root, project, raw, *, mapping=None):
    if len(raw) > 4 * 1024 * 1024:
        raise ValueError("Trace import exceeds 4 MiB")
    value = loads(raw)
    if not isinstance(value, dict):
        raise ValueError("GenericJSON trace must be an object")
    key = "trace-" + uuid.uuid4().hex[:24]
    from iatest.evaluation.traces import normalize
    normalized = normalize(value, run_id=key, trial_id=key, mapping=mapping)
    output = normalized['final_output']
    result = redact({"id": key, "authority": "target_reported", "observability": "O0", "output": output, "canonical_trace": normalized, "raw": value, "imported_at": now()})
    store = EvaluationStore(root, project)
    write_json(store.run_directory(key, operation=True) / "trace.json", result, immutable=True)
    store.ledger.put("traces", key, {k: v for k, v in result.items() if k != "raw"})
    return {k: v for k, v in result.items() if k != "raw"}


def diagnose(root, project, trace_id, oracle_ref=None, profile_ref=None):
    store = EvaluationStore(root, project)
    trace = read_json(store.run_directory(trace_id, operation=True) / "trace.json")
    oracle = store.resolve(oracle_ref)[1] if oracle_ref else None
    _, profile = store.resolve(profile_ref)
    result = {"id": "diagnose-" + uuid.uuid4().hex[:24], "trace_id": trace_id, **grade(oracle, profile, {"output": trace["output"]}, None, [], purpose="diagnostic"), "grade_revision": 1}
    if trace.get('canonical_trace'):
        from iatest.evaluation.metrics import evaluate_metrics
        result['metric_results'] = evaluate_metrics(profile, oracle, trace['canonical_trace'], {}, result)
    write_json(store.run_directory(result["id"], operation=True) / "result.json", result, immutable=True)
    store.ledger.put("diagnoses", result["id"], result)
    return result


def select_grade(store, run_id, trial_id, revision='original'):
    directory = store.run_directory(run_id) / 'trials' / trial_id
    original = read_json(directory / 'result.json', 4194304)
    if revision == 'original': return original, None
    if revision == 'latest':
        paths = list((directory / 'revisions').glob('*.json'))
        if not paths:
            legacy = list(directory.glob('result-r*.json'))
            return (read_json(max(legacy, key=lambda p: int(p.stem.split('-r')[-1])), 4194304) if legacy else original), None
        path = max(paths, key=lambda p: int(p.stem))
    elif revision.isdigit() and int(revision) >= 1:
        if revision == '1': return original, None
        path = directory / 'revisions' / (str(int(revision)) + '.json')
    else:
        raise ValueError('Revision must be original, latest or a positive revision number')
    record = read_json(path, 16777216)
    from iatest.evaluation.runtime_contracts import validate_runtime
    validate_runtime('grade_revision', record)
    if record['trial_id'] != trial_id or record['run_id'] != run_id:
        raise ValueError('Revision identity differs')
    return record['grade'], record


def select_report(store, run_id, *, revision='original'):
    directory = store.run_directory(run_id)
    if revision == 'original': return read_json(directory / 'report.json', 67108864)
    if revision != 'latest' and not (revision.isdigit() and int(revision) >= 1):
        raise ValueError('Unknown report revision selector')
    from iatest.evaluation.service import frozen_value
    from iatest.evaluation.grading import summarize
    manifest = read_json(directory / 'manifest.json', 67108864)
    suite = frozen_value(manifest, manifest['root_ref'])
    dataset = frozen_value(manifest, suite['dataset_ref'])
    selected = set(suite.get('case_ids', [c['id'] for c in dataset['cases']]))
    cases = [c for c in dataset['cases'] if c['id'] in selected]
    rows, records = [], []
    for slot in manifest['slots']:
        row, record = select_grade(store, run_id, slot['trial_id'], revision)
        rows.append(row)
        if record: records.append(record)
    bindings = sorted({digest({'rubric': r['rubric_sha256'], 'model': r['model_snapshot']}) for r in records if r['actor'] == 'judge'})
    if manifest.get('workload_id'):
        # Admission chunks contain sampled, repeated cases rather than a fixed suite.
        # The parent workload alone owns cohort denominators and its release gate.
        value = {**read_json(directory / 'report.json', 67108864), 'revision_selector': revision, 'grade_revisions': {r['trial_id']: r['grade_revision'] for r in rows}, 'trials': rows, 'judge_bindings': bindings, 'created_at': now()}
        write_json(directory / ('report-' + revision + '.json'), value)
        from iatest.evaluation.report_views import report_sections
        atomic_write_text(directory / ('report-' + revision + '.html'), '<!doctype html><meta charset="utf-8">' + report_sections(value), private=True)
        return value
    targets = []
    for target_ref in suite['target_refs']:
        for profile_ref in sorted({c['profile_ref'] for c in cases}):
            from iatest.evaluation.thresholds import bind_profile
            profile = bind_profile(manifest, suite, frozen_value(manifest, profile_ref))
            chosen = [c for c in cases if c['profile_ref'] == profile_ref]
            subset = [r for r in rows if r['target_ref'] == target_ref and r['case_id'] in {c['id'] for c in chosen}]
            targets.append({'target_id': frozen_value(manifest, target_ref)['id'], 'profile_id': profile['id'], **summarize(subset, chosen, suite['trials'], suite.get('gates', {}), purpose=suite['purpose'], critical_metrics=profile.get('critical_metrics', []))})
            from iatest.evaluation.metrics import aggregate_metrics
            targets[-1]['metric_results'] = aggregate_metrics(subset, chosen, suite['trials'], profile, targets[-1])
            from iatest.evaluation.thresholds import summary_thresholds
            summary_thresholds(targets[-1], profile, subset, purpose=suite['purpose'])
    states = {t['gate_verdict'] for t in targets}
    verdict = 'not_evaluated' if suite['purpose'] == 'diagnostic' else 'failed' if 'failed' in states else 'passed' if states == {'passed'} else 'inconclusive'
    value = {'schema_version': 1, 'run_id': run_id, 'revision_selector': revision, 'grade_revisions': {r['trial_id']: r['grade_revision'] for r in rows}, 'gate_verdict': verdict, 'targets': targets, 'trials': rows, 'judge_bindings': bindings, 'created_at': now()}
    # Views are recomputed; append-only trial revisions remain the facts.
    write_json(directory / ('report-' + revision + '.json'), value)
    from iatest.evaluation.report_views import report_sections
    atomic_write_text(directory / ('report-' + revision + '.html'), '<!doctype html><meta charset="utf-8"><title>Agent grade revision</title>' + report_sections(value), private=True)
    return value
