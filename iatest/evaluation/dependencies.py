"""Template publication effects; frozen runs never follow mutable dependencies."""
from iatest.evaluation.contracts import digest
from iatest.evaluation.storage import now


def compatible_template(before, after):
    old = {m['metric_id']: m for m in before['metrics']}
    new = {m['metric_id']: m for m in after['metrics']}
    return all(name in new and all(old[name].get(k) == new[name].get(k) for k in ('version', 'direction', 'threshold')) for name in old)


def template_published(store, before, after):
    if before is None or digest(before) == digest(after): return
    reference = 'assets/agent/metric-templates/' + after['id'] + '.json'
    compatible = compatible_template(before, after)
    event = store.ledger.emit('metric_template_activated', {'template_ref': reference, 'before_sha256': digest(before), 'after_sha256': digest(after), 'compatible': compatible, 'activated_at': now()}, digest([reference, before, after]))
    for recipe in store.list('generation_recipe'):
        if recipe['metric_template_ref'] != reference: continue
        pinned = recipe.get('template_version_policy') == 'pinned'
        state = 'pinned' if pinned else 'needs_regeneration' if compatible else 'needs_revalidation'
        store.ledger.put('recipe_health', recipe['id'], {'id': recipe['id'], 'state': state, 'template_ref': reference, 'recipe_sha256': digest(recipe), 'before_sha256': digest(before), 'after_sha256': digest(after), 'event_id': event, 'checked_at': now(), 'existing_datasets_unchanged': True})


def validate_recipe_template(store, manifest, recipe):
    reference = recipe['metric_template_ref']
    if recipe.get('template_version_policy') == 'pinned' and reference not in recipe.get('dependency_pins', {}):
        raise ValueError('Pinned generation recipe needs an explicit template dependency pin')
    state = store.ledger.get('recipe_health', recipe['id'], {})
    if state.get('state') == 'needs_revalidation' and state.get('recipe_sha256') == digest(recipe):
        raise ValueError('Template changed incompatibly; revalidate a new recipe version before generation')
