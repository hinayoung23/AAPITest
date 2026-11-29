import copy

import pytest

from iatest.evaluation.costs import target_cost
from iatest.evaluation.contracts import digest
from iatest.evaluation.history import enroll_collector, export_receipt, evaluate_receipt
from iatest.evaluation.releases import rollback
from iatest.evaluation.service import run_suite, runtime_metadata
from test_evaluation_delivery import reference_assets


def test_authenticated_history_regrades_without_calling_external_target(tmp_path, monkeypatch):
    store, _, _ = reference_assets(tmp_path)
    result = run_suite(tmp_path, 'demo', 'assets/agent/suites/answer.json')
    trial = store.ledger.list('slots')[0]
    monkeypatch.setenv('HISTORY_TEST_SIGNING', 'synthetic-test-signing-reference')
    enroll_collector(tmp_path, 'lab', 'HISTORY_TEST_SIGNING', runtime_metadata()['implementation_sha256'])
    receipt = export_receipt(tmp_path, 'demo', result.run_id, trial['trial_id'], 'lab')
    profile = store.get('profile', 'answer')
    profile.update(version='history', evaluation_modes=['active', 'verified_history'])
    store.import_asset('profile', profile)
    monkeypatch.setattr('iatest.evaluation.stdio.StdioAgent.start', lambda *args: pytest.fail('Historical evaluation must never invoke a target'))
    evaluated = evaluate_receipt(tmp_path, 'demo', receipt, purpose='release_gate', profile_ref='assets/agent/profiles/answer.json')
    assert evaluated['gate_verdict'] == 'passed' and evaluated['external_requests'] == 0
    assert evaluated['trials'][0]['historical_source']['source_run_id'] == result.run_id
    assert evaluated['trials'][0]['trial_id'] != trial['trial_id']
    assert evaluate_receipt(tmp_path, 'demo', receipt, purpose='release_gate', profile_ref='assets/agent/profiles/answer.json') == evaluated
    forged = copy.deepcopy(receipt); forged['trial_result']['quality_verdict'] = 'failed'
    with pytest.raises(PermissionError, match='signature'):
        evaluate_receipt(tmp_path, 'demo', forged, purpose='release_gate', profile_ref='assets/agent/profiles/answer.json')


def test_atomic_rollback_restores_old_pointers_but_keeps_frozen_graph(tmp_path):
    store, _, _ = reference_assets(tmp_path)
    before = store.get('fixture', 'policy')
    changed = copy.deepcopy(before); changed.update(version='2', initial_state={'days': 30, 'documents': [{'id': 'policy', 'text': '退款期限为30天。'}]})
    release = store.activate_bundle([('fixture', changed)])
    frozen = store.freeze('assets/agent/suites/answer.json')
    restored = rollback(tmp_path, 'demo', release['release_id'])
    assert restored['state'] == 'rolled_back'
    assert store.get('fixture', 'policy') == before
    assert frozen['assets']['assets/agent/fixtures/policy.json']['value'] == changed
    assert rollback(tmp_path, 'demo', release['release_id']) == restored
    assert (store.base / 'assets/agent/versions/fixture/policy' / (digest(changed) + '.json')).exists()


def test_cost_requires_disjoint_items_and_complete_frozen_prices():
    price = {'currency': 'USD', 'version': 'v1', 'effective_on': '2026-11-16', 'per_million_tokens': {'input_uncached': 2, 'input_cache_read': 1, 'output_nonreasoning': 4}}
    usage = {'billable_items': [{'kind': 'input_uncached', 'tokens': 900}, {'kind': 'input_cache_read', 'tokens': 100}, {'kind': 'output_nonreasoning', 'tokens': 200}]}
    assert target_cost(usage, price)['value'] == pytest.approx(.0027)
    assert target_cost({'total_tokens': 1200}, price) is None
    assert target_cost({'billable_items': usage['billable_items'][:-1]}, price) is None
    with pytest.raises(ValueError, match='disjoint'):
        target_cost({'billable_items': usage['billable_items'] + [usage['billable_items'][0]]}, price)
