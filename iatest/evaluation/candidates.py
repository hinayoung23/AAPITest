"""Explicit selection of validated AI candidate bundles."""
from iatest.evaluation.contracts import digest, validate_asset
from iatest.evaluation.metrics import validate_template
from iatest.evaluation.storage import EvaluationStore, read_json, now


def activate(root, project, operation_id):
    store = EvaluationStore(root, project)
    candidate = store.ledger.get("candidates", operation_id)
    if not candidate or candidate["state"] not in {"validated", "activated"}:
        raise ValueError("Only a validated compatible candidate can be activated")
    if candidate["state"] == "activated":
        return candidate
    bundle = read_json(store.run_directory(operation_id, operation=True) / "candidate.json", 67108864)
    if "dataset" in bundle:
        dataset = bundle["dataset"]
        entries = [("oracle", row) for row in bundle["oracles"]] + [("dataset", dataset)]
        if digest(dataset) != candidate["candidate"]["sha256"]:
            raise ValueError("Candidate digest changed")
    else:
        template, registry = bundle["metric_template"], bundle["source_registry"]
        if validate_template(template, registry) or digest(template) != candidate["candidate"]["sha256"]:
            raise ValueError("Candidate implementation/digest differs")
        entries = [("source_registry", registry), ("metric_template", template)]
        entries.extend(('profile', profile) for profile in bundle.get('profiles', []))
    for kind, value in entries:
        validate_asset(kind, value)
    directory = store.run_directory(operation_id, operation=True)
    manifest = read_json(directory / ('validation-basis.json' if (directory / 'validation-basis.json').exists() else 'manifest.json'), 67108864)
    release = store.activate_bundle(entries, basis=manifest, channel=candidate.get('activation_channel', 'release'))
    result = {**candidate, **release, "state": "activated", "activated_at": now()}
    store.candidate(operation_id, result)
    return result
