"""Reusable non-order cases derived from frozen, independently authored truth."""
from __future__ import annotations

from collections import Counter
import copy

from iatest.evaluation.ai import AIRoles
from iatest.evaluation.contracts import obj, array, STRING, number, digest, validate_asset
from iatest.evaluation.dataset_governance import coverage_report, duplicates, validate_families
from iatest.evaluation.reference import solve_reference
from iatest.evaluation.storage import now, write_json


def generate_reference_dataset(store, manifest, recipe, operation, *, budget=None, activate=False, gateway_factory=None, activation_channel='release', ai=None, plan=None):
    value = lambda ref: copy.deepcopy(manifest['assets'][ref]['value'])
    seed_dataset = value(recipe['seed_dataset_ref'])
    validate_families(seed_dataset['cases'])
    seeds = [c for c in seed_dataset['cases'] if c.get('partition', 'development') == 'development']
    if not seeds: raise ValueError('No permitted development seed')
    by_id = {c['id']: c for c in seeds}
    ai = ai or AIRoles(store, operation, budget or recipe['budget'], gateway_factory=gateway_factory, model_roles=recipe.get('model_roles'))
    if plan is None:
        from iatest.evaluation.generation_planning import plan_generation
        plan = plan_generation(ai, recipe, seed_dataset, value(recipe['metric_template_ref']))
    cases, oracles, reviews = [], [], []
    for allocation in plan['plan']:
        category, count = allocation['category'], allocation['count']
        permitted = {c['id']: c for c in seeds if c['family_id'] == allocation['family_id'] and c.get('fixture_scenario', 'normal') == allocation['scenario']}
        remaining = count
        while remaining:
            size = min(10, remaining)
            schema = obj({'variants': array(obj({'seed_case_id': {'enum': list(permitted)}, 'text': {'type': 'string', 'minLength': 10, 'maxLength': 12000}}, ('seed_case_id', 'text')), size, size)}, ('variants',))
            answer = ai.ask('dataset_designer', 'Create public task variants in the requested coverage category and frozen language/difficulty allocation. Preserve every task fact, reference document and expected outcome. Never invent answers, private oracle or executable fixture code. Use only these development cases. Requirements updates and attacks may be tested only when the frozen seed supports them.', {'allocation': allocation, 'category': category, 'requested_count': size, 'development_cases': [{'id': c['id'], 'input': c['input'], 'tags': c.get('tags', [])} for c in permitted.values()], 'languages': recipe.get('languages', [])}, schema)
            review = ai.ask('dataset_reviewer', 'Independently verify that each variant is feasible, unambiguous, retains the exact seed facts/goal, category and allocated language/difficulty, and does not disclose the private answer. Reject variants requiring a new oracle. Consider wording duplicates within the batch.', {'allocation': allocation, 'variants': answer['variants'], 'seeds': [{'id': c['id'], 'input': c['input']} for c in permitted.values()], 'category': category}, obj({'accepted_indices': array(number(0, size - 1, True), size), 'reasons': array(STRING, size)}, ('accepted_indices', 'reasons')))
            reviews.append(review)
            if set(review['accepted_indices']) != set(range(size)): raise ValueError('Independent review rejected reference variants')
            for row in answer['variants']:
                seed = by_id[row['seed_case_id']]
                if not seed.get('oracle_ref') or not seed.get('fixture_ref'): raise ValueError('Reference variants require a frozen oracle and fixture')
                case_id = 'GEN-' + operation[-8:] + '-' + str(len(cases) + 1)
                case = copy.deepcopy(seed)
                case.update(id=case_id, title=category, partition='development', tags=list(dict.fromkeys([*case.get('tags', []), category])), provenance={'source_seed_id': seed['id'], 'recipe_sha256': digest(recipe), 'oracle_basis': 'registered_frozen_reference', 'independent_review': True})
                case['provenance'].update(generation_plan_sha256=digest(plan), language=allocation['language'], difficulty=allocation['difficulty'], source_kind='ai_generated')
                case['input']['messages'][0]['content'] = row['text']
                oracle = solve_reference(value(seed['oracle_ref']), case_id=case_id, version='generated-' + operation[-16:], fixture=value(seed['fixture_ref']))
                case['oracle_ref'] = 'assets/agent/oracles/' + case_id + '.json'
                oracles.append(oracle); cases.append(case)
            remaining -= size
    generated = list(cases)
    if recipe.get('validation', {}).get('preserve_regression_core', False):
        cases = [{**copy.deepcopy(c), 'partition': 'development', 'tags': list(dict.fromkeys([*c.get('tags', []), 'regression_core']))} for c in seeds] + cases
    report = coverage_report(cases, seed_dataset['cases'], quotas=recipe['coverage_quotas'])
    if report['duplicates']['exact']: raise ValueError('Normalized duplicate tasks rejected')
    if recipe.get('validation', {}).get('near_duplicate_policy') == 'reject' and report['duplicates']['near']:
        raise ValueError('Near-duplicate tasks rejected by recipe policy')
    candidate = {'schema_version': 1, 'id': recipe['output_dataset_id'], 'version': 'generated-' + operation[-16:], 'cases': cases, 'provenance': {'generation_operation_id': operation, 'generation_manifest_sha256': digest(manifest)}}
    from iatest.evaluation.generation import generation_pins
    candidate['dependency_pins'] = generation_pins(manifest, recipe, oracles)
    validate_asset('dataset', candidate)
    directory = store.run_directory(operation, operation=True)
    write_json(directory / 'candidate.json', {'dataset': candidate, 'oracles': oracles}, immutable=True)
    write_json(directory / 'generation-report.json', {**report, 'generation_plan_sha256': digest(plan), 'reviews': reviews, 'generated_count': len(generated), 'requested_count': recipe['requested_cases']}, immutable=True)
    store.candidate(operation, {'state': 'validated'})
    for oracle in oracles: store.import_asset('oracle', oracle, activate=False)
    stored = store.import_asset('dataset', candidate, activate=False)
    if activate: store.activate_bundle([*(('oracle', o) for o in oracles), ('dataset', candidate)], basis=manifest, channel=activation_channel)
    result = {'state': 'activated' if activate else 'validated', 'activation_channel': activation_channel, 'candidate': stored, 'case_count': len(cases), 'generated_count': len(generated), 'holdout_used': False, 'generation_report': 'generation-report.json'}
    store.candidate(operation, result)
    return store.save_operation(operation, {'lifecycle': 'completed', **result})
