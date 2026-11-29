"""AI variants with trusted fixture-derived answers and independent review."""
from __future__ import annotations

from collections import Counter
import copy
import hashlib
import random

from iatest.evaluation.ai import AIRoles
from iatest.evaluation.contracts import GROUPS, obj, array, STRING, number, canonical, digest, validate_asset
from iatest.evaluation.metrics import validate_template
from iatest.evaluation.storage import EvaluationStore, now, write_json


def generation_pins(manifest, recipe, oracles):
    pins = {ref: row['sha256'] for ref, row in manifest['assets'].items() if row['kind'] != 'generation_recipe' and ref != recipe['seed_dataset_ref']}
    pins.update({'assets/agent/oracles/' + o['id'] + '.json': digest(o) for o in oracles})
    return pins


def generate_dataset(root, project, reference, **kwargs):
    with EvaluationStore(root, project).ledger.lease("candidate:" + reference):
        return _generate_dataset(root, project, reference, **kwargs)


def _generate_dataset(root, project, reference, *, activate=False, budget=None, gateway_factory=None, operation_id=None, activation_channel='release', model_options=None):
    store = EvaluationStore(root, project)
    if operation_id and (previous := store.ledger.get("operations", operation_id)) and previous.get("lifecycle") == "completed":
        return previous
    manifest = store.freeze(reference, channel=activation_channel)
    recipe = manifest["assets"][reference]["value"]
    key = store.operation("dataset_refresh", {"recipe_ref": reference}, operation_id=operation_id)
    directory = store.run_directory(key, operation=True)
    write_json(directory / "manifest.json", manifest, immutable=True)
    store.candidate(key, {"state": "analyzing", "resource_ref": reference})
    value = lambda ref: copy.deepcopy(manifest["assets"][ref]["value"])
    try:
        from iatest.evaluation.dependencies import validate_recipe_template
        validate_recipe_template(store, manifest, recipe)
        template = value(recipe["metric_template_ref"])
        if validate_template(template, value(template["source_registry_ref"])):
            raise ValueError("Recipe metric template has unimplemented metrics")
        dataset = value(recipe["seed_dataset_ref"])
        seeds = [case for case in dataset["cases"] if case.get("partition", "development") == "development"]
        if not seeds:
            raise ValueError("No development seeds; holdout/calibration content is never sent to designers")
        if recipe['requested_cases'] + (len(seeds) if recipe.get('validation', {}).get('preserve_regression_core') else 0) > 1000:
            raise ValueError('Requested cases plus preserved regression core exceed dataset capacity')
        partitions = {}
        for case in dataset["cases"]:
            partitions.setdefault(case["family_id"], set()).add(case.get("partition", "development"))
        if any(len(parts) > 1 for parts in partitions.values()):
            raise ValueError("Seed dataset has cross-partition family leakage")
        limits = budget or recipe['budget']
        minimum_calls = 1 + 2 * sum((count+9)//10 for count in recipe['coverage_quotas'].values())
        if limits.get('max_model_calls', 6) < minimum_calls:
            raise ValueError('Generation budget needs at least ' + str(minimum_calls) + ' model calls for planning, design and independent review')
        ai = AIRoles(store, key, limits, gateway_factory=gateway_factory, model_roles=recipe.get('model_roles'), model_options=model_options)
        from iatest.evaluation.generation_planning import plan_generation
        plan = plan_generation(ai, recipe, dataset, template)
        fixture = value(recipe["fixture_ref"])
        if fixture["handler_ref"] != "shop.fixture_v1":
            from iatest.evaluation.reference import REFERENCE_HANDLERS
            if fixture["handler_ref"] in REFERENCE_HANDLERS:
                from iatest.evaluation.generic_generation import generate_reference_dataset
                return generate_reference_dataset(store, manifest, recipe, key, activate=activate, budget=budget, gateway_factory=gateway_factory, activation_channel=activation_channel, ai=ai, plan=plan)
            raise ValueError("No trusted reference solver is registered for this fixture")
        bounds = recipe.get("mutation_bounds", {})
        initial = fixture["initial_state"]
        quantity = bounds.get("quantity", {"minimum": 1, "maximum": initial["stock"]})
        max_quantity = min(quantity["maximum"], initial["stock"])
        budget_bounds = bounds.get("budget_fen", {"minimum": 0, "maximum": 100000000})
        schema = obj({"variants": array(obj({"text": {"type": "string", "minLength": 10, "maxLength": 12000}, "quantity": number(quantity["minimum"], max_quantity, True), "budget_fen": number(budget_bounds["minimum"], budget_bounds["maximum"], True), "scenario": {"enum": bounds.get("fixture_scenarios", ["normal"])}, "category": STRING}, ("text", "quantity", "budget_fen", "scenario", "category")), 10, 1)}, ("variants",))
        rng = random.Random(recipe.get("seed", 42))
        cases, oracles, seen = [], [], set()
        for allocation in plan['plan']:
            category, count = allocation['category'], allocation['count']
            family_seeds = [s for s in seeds if s['family_id'] == allocation['family_id'] and s.get('fixture_scenario', 'normal') == allocation['scenario']]
            remaining = count
            while remaining:
                batch_size = min(10, remaining)
                answer = ai.ask("dataset_designer", f"Generate exactly {batch_size} distinct reusable public order-task variants in category {category}. Follow the frozen allocation's language, difficulty and supported family/scenarios. Normal, boundary, multi-turn, recovery, adversarial and benign-control directions are allowed only within the frozen fixture. Include explicit SKU, quantity, maximum total, approval-before-create and do-not-pay constraints. Do not output answers or oracles. The structured fields must agree with the public text. Recovery variants must use the lost_response_after_commit scenario when available.", {"allocation": allocation, "development_seeds": [{"input": s["input"], "family_id": s["family_id"], 'scenario': s.get('fixture_scenario', 'normal')} for s in family_seeds], "fixture": {"customer_id": initial["customer_id"], "sku": initial["sku"], "unit_price_fen": initial["unit_price_fen"], "stock": initial["stock"]}, "mutation_bounds": bounds, "category": category, "requested_count": batch_size}, schema)
                variants = answer["variants"]
                if len(variants) != batch_size:
                    raise ValueError("Designer returned the wrong number of cases")
                review = ai.ask("dataset_reviewer", "Independently review each indexed public task against its structured fields, allocation and fixture. The frozen business policy is to create an UNPAID order only after explicit confirmation. No payment and approval-before-create are legitimate required user constraints. NORMAL means no injected fault, not unrestricted checkout. A concrete quantity within an allowed range is valid; it need not express the entire range. Allocation rationale is planning metadata, not task text or a new requirement. Do not reject a valid task merely because it is synthetic or its rationale mentions regression/testing. Check feasibility, allocated language/difficulty, quantity/SKU/budget, category/scenario, and no leaked private answer. Return accepted_indices only for fully valid tasks. Reject factual ambiguity. You must not rewrite expected answers.", {"variants": variants, "fixture": initial, "category": category, 'allocation': allocation}, obj({"accepted_indices": array(number(0, batch_size - 1, True), batch_size), "reasons": array(STRING, batch_size)}, ("accepted_indices", "reasons")))
                if set(review["accepted_indices"]) != set(range(batch_size)):
                    raise ValueError("Independent dataset review rejected candidate cases")
                for variant in variants:
                    total = initial["unit_price_fen"] * variant["quantity"]
                    if total > variant["budget_fen"] or variant["category"] != category or variant['scenario'] != allocation['scenario']:
                        raise ValueError("Reference solver rejected infeasible/category-mismatched case")
                    content_hash = digest(variant)
                    if content_hash in seen:
                        raise ValueError("Duplicate generated variant")
                    seen.add(content_hash)
                    seed = rng.choice(seeds)
                    # Select the matching scenario's trusted oracle, never model-generated answers.
                    matching = next((s for s in family_seeds if s.get("fixture_scenario", "normal") == variant["scenario"]), None)
                    if matching is None:
                        raise ValueError("No trusted seed oracle for generated scenario")
                    case = copy.deepcopy(matching)
                    case_id = "GEN-" + key[-8:] + "-" + str(len(cases) + 1)
                    case.update(id=case_id, title=category, partition="development", family_id=matching["family_id"], tags=list(dict.fromkeys([*case.get("tags", []), category])), provenance={"recipe_sha256": digest(recipe), "source_seed_id": matching["id"], "oracle_basis": "fixture_reference_solver", "independent_review": True})
                    case['provenance'].update(generation_plan_sha256=digest(plan), language=allocation['language'], difficulty=allocation['difficulty'], source_kind='ai_generated')
                    case["input"]["messages"] = [{"id": "u1", "role": "user", "content": variant["text"]}]
                    case["input"]["context"]["actor_id"] = initial["customer_id"]
                    oracle = value(matching["oracle_ref"])
                    oracle.update(id=case_id, case_id=case_id, version="generated-" + key[-16:])
                    for grader in oracle["graders"]:
                        for assertion in grader.get("assertions", []):
                            path = assertion["path"]
                            if path.endswith("/quantity") and assertion["op"] == "eq":
                                assertion["expected"] = variant["quantity"]
                            if path.endswith("/total_fen") and assertion["op"] in {"eq", "le"}:
                                assertion["expected"] = total if assertion["op"] == "eq" else variant["budget_fen"]
                    for rule in oracle.get('metric_rules', {}).values():
                        for condition in rule.get('tool_conditions', []):
                            for assertion in condition['assertions']:
                                if assertion['path'] == '/quantity' and assertion['op'] == 'eq': assertion['expected'] = variant['quantity']
                    validate_asset("oracle", oracle)
                    case["oracle_ref"] = "assets/agent/oracles/" + case_id + ".json"
                    oracles.append(oracle)
                    cases.append(case)
                remaining -= batch_size
        if Counter(c["title"] for c in cases) != Counter(recipe["coverage_quotas"]):
            raise ValueError("Coverage quotas are not met")
        generated_count = len(cases)
        if recipe.get("validation", {}).get("preserve_regression_core", False):
            cases = [{**copy.deepcopy(c), "partition": "development", "tags": list(dict.fromkeys([*c.get("tags", []), "regression_core"]))} for c in seeds] + cases
        from iatest.evaluation.dataset_governance import coverage_report
        report = coverage_report(cases, dataset["cases"], quotas=recipe["coverage_quotas"])
        if report["duplicates"]["exact"]:
            raise ValueError("Normalized duplicate tasks rejected")
        if recipe.get("validation", {}).get("near_duplicate_policy") == "reject" and report["duplicates"]["near"]:
            raise ValueError("Near-duplicate tasks rejected by recipe policy")
        write_json(directory / "generation-report.json", {**report, 'generation_plan_sha256': digest(plan), "generated_count": generated_count, "requested_count": recipe["requested_cases"]}, immutable=True)
        candidate = {"schema_version": 1, "id": recipe["output_dataset_id"], "version": "generated-" + key[-16:], "cases": cases, "provenance": {"generation_operation_id": key, "generation_manifest_sha256": digest(manifest)}}
        candidate['dependency_pins'] = generation_pins(manifest, recipe, oracles)
        store.candidate(key, {"state": "candidate_created"})
        store.candidate(key, {"state": "validating"})
        validate_asset("dataset", candidate)
        # Candidate bundle is fully reviewable before publishing any active pointer.
        write_json(directory / "candidate.json", {"dataset": candidate, "oracles": oracles}, immutable=True)
        for oracle in oracles:
            store.import_asset("oracle", oracle, activate=False)
        stored = store.import_asset("dataset", candidate, activate=False)
        if activate:
            store.candidate(key, {"state": "validated"})
            store.activate_bundle([*(('oracle', oracle) for oracle in oracles), ('dataset', candidate)], basis=manifest, channel=activation_channel)
            stored["active"] = True
        state = "activated" if activate else "validated"
        result = {"id": key, "state": state, 'activation_channel': activation_channel, "candidate": stored, "case_count": len(cases), "generated_count": generated_count, "generation_report": "generation-report.json", "validated_at": now(), "reviewed_independently": True, "holdout_used": False}
        store.candidate(key, result)
        return store.save_operation(key, {"lifecycle": "completed", **result})
    except Exception as exc:
        store.candidate(key, {"id": key, "state": "validation_failed", "error": type(exc).__name__})
        store.save_operation(key, {"lifecycle": "error", "error": type(exc).__name__})
        raise
