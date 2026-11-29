"""CSV/XLSX preview and commit, sharing the existing bounded table reader."""
from __future__ import annotations

import copy

from iatest.application.test_assets import parse_cases
from iatest.evaluation.contracts import loads, validate_asset, references, digest, GROUPS
from iatest.evaluation.storage import EvaluationStore, read_json, write_json


def preview(root, project, raw, filename, dataset_id, version, *, defaults=None, mapping=None):
    store = EvaluationStore(root, project)
    rows = parse_cases(raw, filename)
    from iatest.evaluation.table_mapping import grouped_rows, derived_assets
    groups, errors = grouped_rows(rows, mapping)
    cases, dependencies, generated = [], {}, []
    for members in groups:
        index, row = members[0]
        try:
            if row.get("case_json"):
                case = loads(row["case_json"])
                if not isinstance(case,dict): raise ValueError('case_json must be an object')
            else:
                case = copy.deepcopy(defaults or {})
                case.update({key: val for key, val in row.items() if key in {"title", "profile_ref", "oracle_ref", "family_id", "fixture_ref", "fixture_scenario", "user_driver_ref", "tool_catalog_ref", "partition"} and val})
                case["id"] = row["case_id"]
                case.setdefault("family_id", row["case_id"])
                for field in ("requires", "tags"):
                    if row.get(field):
                        case[field] = loads(row[field]) if isinstance(row[field], str) else row[field]
                case["weight"] = float(row.get("weight") or case.get("weight", 1))
                context = row.get("context") or {}
                context = loads(context) if isinstance(context, str) else context
                public = row.get("input")
                case["input"] = loads(public) if isinstance(public, str) and public else public or {"messages": [{"id": "u1", "role": "user", "content": row.get("input_text", "")}], "context": context}
            # Freeze base dependencies before replacing refs with generated assets.
            for ref in references(case):
                dependencies.update(store.freeze(ref)['assets'])
            extra = derived_assets(store, case, members, dataset_id, version)
            generated_refs = {'assets/agent/' + GROUPS[kind] + '/' + value['id'] + '.json': value for kind, value in extra}
            validate_asset("dataset", {"schema_version": 1, "id": dataset_id, "version": version, "cases": [case]})
            for ref in references(case):
                if ref in generated_refs: continue
                frozen = store.freeze(ref)
                dependencies.update(frozen["assets"])
            oracle = generated_refs.get(case.get('oracle_ref')) or dependencies.get(case.get('oracle_ref'), {}).get('value')
            if oracle and oracle['case_id'] != case['id']:
                raise ValueError("Oracle case identity differs")
            cases.append(case)
            generated.extend(extra)
        except (ValueError, KeyError, TypeError) as exc:
            errors.append({"row": index, "error": str(exc)})
    candidate = {"schema_version": 1, "id": dataset_id, "version": version, "cases": cases}
    if cases:
        try: validate_asset("dataset", candidate)
        except ValueError as exc: errors.append({'row': 0, 'error': str(exc)})
    key = store.operation("dataset_import", {"filename": filename, "dataset_id": dataset_id})
    result = {"id": key, "candidate": candidate, "errors": errors, "valid_cases": len(cases), "dependencies": {"assets": dependencies},
        'generated_assets': generated, 'mapping': mapping or {}, 'source_sha256': __import__('hashlib').sha256(raw).hexdigest()}
    write_json(store.run_directory(key, operation=True) / "preview.json", result, immutable=True)
    # Private expected values stay in the restricted preview document/oracles.
    return {**{key: val for key, val in result.items() if key not in {'dependencies', 'generated_assets'}},
            'generated_assets': [{'kind': kind, 'id': asset['id']} for kind, asset in generated]}


def commit(root, project, batch_id):
    store = EvaluationStore(root, project)
    value = read_json(store.run_directory(batch_id, operation=True) / "preview.json", 67108864)
    if value["errors"] or not value["valid_cases"]:
        raise ValueError("Resolve import errors before committing the dataset")
    store.activate_bundle([*value.get('generated_assets', []), ("dataset", value["candidate"])], basis=value["dependencies"])
    return store.save_operation(batch_id, {"lifecycle": "completed", "dataset_id": value["candidate"]["id"], "version": value["candidate"]["version"], "case_count": value["valid_cases"]})
