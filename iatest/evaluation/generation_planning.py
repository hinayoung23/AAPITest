"""Coverage-guided AI plans constrained to independently solvable seed families."""
from collections import Counter

from iatest.evaluation.contracts import obj, array, STRING, number, digest
from iatest.evaluation.dataset_governance import coverage_report
from iatest.evaluation.storage import write_json


def plan_generation(ai, recipe, dataset, template):
    seeds = [c for c in dataset['cases'] if c.get('partition', 'development') == 'development']
    families = sorted({c['family_id'] for c in seeds})
    languages = recipe.get('languages') or ['unspecified']
    schema = obj({'plan': array(obj({
        'category': {'enum': list(recipe['coverage_quotas'])},
        'count': number(1, recipe['requested_cases'], True),
        'family_id': {'enum': families}, 'language': {'enum': languages},
        'scenario': {'enum': sorted({c.get('fixture_scenario', 'normal') for c in seeds})},
        'difficulty': {'enum': recipe.get('difficulty_levels', ['easy', 'medium', 'hard'])}, 'rationale': STRING,
    }, ('category', 'count', 'family_id', 'scenario', 'language', 'difficulty', 'rationale')), 100, 1)}, ('plan',))
    # Holdout/calibration contribute counts only, never text or private answers.
    context = {'planning_categories': recipe['coverage_quotas'],
               'existing_coverage': coverage_report(dataset['cases'])['coverage'],
               'template_metrics': [{'metric_id': m['metric_id'], 'adaptation': m['adaptation']} for m in template['metrics']],
               'development_cases': [{'id': c['id'], 'family_id': c['family_id'], 'input': c['input'], 'scenario': c.get('fixture_scenario', 'normal'), 'tags': c.get('tags', [])} for c in seeds],
               'mutation_bounds': recipe.get('mutation_bounds', {}),
               'constraints': ['User-driver steps and authorization decisions are inherited unchanged', 'Only the listed family/scenario pairs are supported', 'Normal category uses normal scenario; recovery uses a frozen fault scenario', 'Do not plan new tools, SKU combinations, refusal/withdrawal turns, or lost-response semantics for a normal scenario', 'Difficulty must be supported by the actual frozen scenario; internal IDs and scheduling budgets are metadata, not task text'],
               'languages': languages, 'requested_count': recipe['requested_cases'], 'remaining_model_calls': ai.limits['max_model_calls']-ai.calls-1, 'batch_capacity': 10}
    answer = ai.ask('dataset_designer', 'Plan reusable evaluation variants from coverage gaps, not repeated wording alone. Allocate the exact category quotas across supported development families, languages and difficulty. Explain each allocation briefly. Keep seed facts, required permissions, reference truth and scenario solvability. Do not invent an unsupported task family or use private/holdout text. Existing counts are diagnostics, not permission to remove difficult regression controls.', context, schema)
    totals = Counter()
    for row in answer['plan']:
        if not any(c['family_id'] == row['family_id'] and c.get('fixture_scenario', 'normal') == row['scenario'] for c in seeds): raise ValueError('Generation allocation uses an unsupported family/scenario pair')
        if row['category'] == 'normal' and row['scenario'] != 'normal' or row['category'] == 'recovery' and row['scenario'] == 'normal': raise ValueError('Generation category contradicts its frozen scenario')
        totals[row['category']] += row['count']
    if totals != Counter(recipe['coverage_quotas']): raise ValueError('Generation plan does not conserve category quotas')
    calls = 2 * sum((r['count']+9)//10 for r in answer['plan'])
    if calls > ai.limits['max_model_calls']-ai.calls: raise ValueError('Generation allocations exceed remaining design/review call budget')
    plan = {'schema_version': 1, 'strategy': 'coverage-guided-v1', 'recipe_sha256': digest(recipe), **answer}
    write_json(ai.store.run_directory(ai.operation_id, operation=True) / 'generation-plan.json', plan, immutable=True)
    return plan
