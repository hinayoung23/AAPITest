"""Cost from explicit disjoint billing items and frozen price snapshots only."""
from __future__ import annotations

KINDS = {'input_uncached', 'input_cache_read', 'input_cache_write', 'output_nonreasoning', 'output_reasoning'}


def target_cost(usage, pricing):
    if not pricing or not isinstance(usage, dict): return None
    items = usage.get('billable_items')
    prices = pricing['per_million_tokens']
    if not isinstance(items, list): return None
    quantities = {}
    for item in items:
        if not isinstance(item, dict) or set(item) != {'kind', 'tokens'} or item['kind'] not in KINDS or item['kind'] in quantities or type(item['tokens']) is not int or item['tokens'] < 0:
            raise ValueError('Billing items must be disjoint nonnegative token counts')
        quantities[item['kind']] = item['tokens']
    if set(quantities) != set(prices): return None
    if any(type(v) not in (int, float) or v < 0 for v in prices.values()): raise ValueError('Price rates must be nonnegative')
    return {'value': sum(quantities[k] * prices[k] / 1000000 for k in quantities), 'currency': pricing['currency'], 'price_version': pricing['version'], 'effective_on': pricing['effective_on'], 'source': 'target_reported_billable_items', 'estimated': bool(usage.get('estimated', False)), 'billable_items': items}
