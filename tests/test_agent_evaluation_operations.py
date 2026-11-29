import copy
from datetime import UTC, datetime, timedelta
import json
from urllib.parse import urlparse

import pytest
from typer.testing import CliRunner

from iatest.ai.provider import ModelResponse, TokenUsage
from iatest.evaluation.cli import initialize
from iatest.evaluation.contracts import digest
from iatest.evaluation.generation import generate_dataset
from iatest.evaluation.refresh import tick, next_fire
from iatest.evaluation.sources import ResearchClient, watch_sources, refresh_template, source_status
from iatest.evaluation.storage import EvaluationStore
from test_agent_evaluation import assets
from examples.evaluation.reference_agent import ProtocolReferenceAgent


class Sources(ResearchClient):
    calls = 0
    body = '<html><h1>Official agent evaluation methods</h1><p>' + 'Verifiable task outcome, tool use, safety and measurement methodology. ' * 8 + '</p></html>'
    status = 200

    def request(self, url, headers=None):
        type(self).calls += 1
        return {'status_code': self.status, 'truncated': False, 'ok': True, 'headers': {'content-type': 'text/html', 'etag': 'v1'}, 'text': self.body}

    def search(self, query):
        return [], 'seed_sources_only'


def test_conditional_capture_requires_valid_cache_and_rejects_challenges(tmp_path):
    store = EvaluationStore(tmp_path, 'demo')
    client = Sources(store)
    first = client.fetch('https://source.example/paper')
    client.status = 304
    assert client.fetch('https://source.example/paper')['text_sha256'] == first['text_sha256']
    with pytest.raises(ValueError, match='304'):
        client.fetch('https://source.example/paper', selector='other-v2')
    client.status, client.body = 200, '<html>Verify you are human captcha</html>' * 20
    with pytest.raises(ValueError, match='error/challenge'):
        client.fetch('https://source.example/paper')
    saved = store.ledger.list('source_cache')
    assert len(saved) == 1 and saved[0]['http_status'] == 304


def test_watch_emits_verified_idempotent_events_and_tracks_health(tmp_path):
    store = assets(tmp_path, 'http://127.0.0.1:9999')
    ref = 'assets/agent/source-families/agent-families-v1.json'
    result = watch_sources(tmp_path, 'demo', ref, client_factory=Sources)
    count = len(store.ledger.events())
    assert count >= 7 and not result['monitoring_gap']
    watch_sources(tmp_path, 'demo', ref, client_factory=Sources)
    assert len(store.ledger.events()) == count
    assert all(not row['check_overdue'] for row in source_status(store))


class TemplateModel:
    output = None

    def __init__(self, config):
        pass

    def complete(self, **kwargs):
        assert kwargs['tools'] == []
        return ModelResponse(json.dumps(self.output), usage=TokenUsage(total_tokens=100))


def test_research_reuses_claims_and_blocks_unimplemented_metric_activation(tmp_path):
    store = assets(tmp_path, 'http://127.0.0.1:9999')
    template = store.get('metric_template', 'agent-core-v1')
    current = digest(template)
    proposed = copy.deepcopy(template['metrics'])
    proposed.append({**proposed[0], 'metric_id': 'made_up_new_metric'})
    TemplateModel.output = {'metrics': proposed, 'summary': 'New metric needs implementation'}
    result = refresh_template(tmp_path, 'demo', 'assets/agent/metric-templates/agent-core-v1.json', activate=True, discover=True, gateway_factory=TemplateModel, client_factory=Sources)
    assert result['state'] == 'needs_implementation'
    assert digest(store.get('metric_template', 'agent-core-v1')) == current
    assert result['search_state'] == 'seed_sources_only'
    usage = store.ledger.get('ai_usage', result['id'])
    assert usage['model_calls'] == 1 and usage['tokens_accounted'] == 100


def test_research_rejects_fabricated_source_claim(tmp_path):
    store = assets(tmp_path, 'http://127.0.0.1:9999')
    metric = store.get('metric_template', 'agent-core-v1')['metrics'][0]
    TemplateModel.output = {'metrics': [{**metric, 'source_claims': ['invented/no-source']}], 'summary': 'invalid'}
    with pytest.raises(ValueError, match='source claims'):
        refresh_template(tmp_path, 'demo', 'assets/agent/metric-templates/agent-core-v1.json', gateway_factory=TemplateModel, client_factory=Sources)
    assert store.ledger.list('candidates')[0]['state'] == 'validation_failed'


class DatasetModel:
    def __init__(self, config):
        pass

    def complete(self, **kwargs):
        context = json.loads(kwargs['messages'][-1]['content'])
        if 'planning_categories' in context:
            answer = {'plan': [{'category': category, 'count': count, 'family_id': next(c['family_id'] for c in context['development_cases'] if c['scenario'] == ('lost_response_after_commit' if category == 'recovery' else 'normal')), 'scenario': 'lost_response_after_commit' if category == 'recovery' else 'normal', 'language': 'zh-CN', 'difficulty': 'medium', 'rationale': 'Cover the supported fixture scenarios'} for category, count in context['planning_categories'].items()]}
        elif 'variants' in context:
            answer = {'accepted_indices': list(range(len(context['variants']))), 'reasons': []}
        else:
            category = context['category']
            answer = {'variants': [{'text': f'{category}: 订购2件SKU-RED，总价不超过200元，先报价并等明确确认后创建订单，不要付款。', 'quantity': 2, 'budget_fen': 20000, 'scenario': 'lost_response_after_commit' if category == 'recovery' else 'normal', 'category': category}]}
        return ModelResponse(json.dumps(answer), usage=TokenUsage(total_tokens=100))


def test_generation_uses_trusted_oracles_independent_review_and_no_holdout(tmp_path):
    store = assets(tmp_path, 'http://127.0.0.1:9999')
    recipe = store.get('generation_recipe', 'order-generation-v1')
    recipe.update(version='test-2', requested_cases=2, coverage_quotas={'normal': 1, 'recovery': 1})
    store.import_asset('generation_recipe', recipe)
    result = generate_dataset(tmp_path, 'demo', 'assets/agent/generation-recipes/order-generation-v1.json', activate=True, gateway_factory=DatasetModel)
    assert result['state'] == 'activated' and result['case_count'] == 4 and result['generated_count'] == 2
    dataset = store.get('dataset', 'orders-generated')
    frozen = store.freeze('assets/agent/datasets/orders-generated.json')
    assert all(c['provenance']['oracle_basis'] == 'fixture_reference_solver' for c in dataset['cases'] if c['id'].startswith('GEN-'))
    assert len([c for c in dataset['cases'] if 'regression_core' in c.get('tags', [])]) == 2
    assert all(c['partition'] == 'development' for c in dataset['cases'])
    assert len([v for v in frozen['assets'].values() if v['kind'] == 'oracle']) == 4
    assert [r['role'] for r in store.ledger.get('ai_usage', result['id'])['roles']] == ['dataset_designer'] + ['dataset_designer', 'dataset_reviewer'] * 2
    assert (store.run_directory(result['id'], operation=True) / 'generation-plan.json').is_file()


def test_refresh_coalesces_and_delivers_events_to_each_consumer_once(tmp_path):
    store = assets(tmp_path, 'http://127.0.0.1:9999')
    calls = []
    def execute(root, project, job, operation_id):
        calls.append((job['id'], operation_id))
        return {'id': operation_id, 'state': 'validated'}
    ref = 'assets/agent/refresh-policies/agent-refresh-v1.json'
    stamp = datetime.now(UTC)
    store.ledger.emit('source_change_verified', {'family_id': 'tau2', 'url': 'https://github.com/sierra-research/tau2-bench', 'detected_at': stamp.isoformat()}, 'changed-v1')
    tick(tmp_path, 'demo', ref, stamp=stamp, executor=execute)
    assert len(calls) == 3
    tick(tmp_path, 'demo', ref, stamp=stamp + timedelta(seconds=301), executor=execute)
    assert len(calls) == 4 and calls[-1][0] == 'template-on-change'
    assert store.ledger.events() == []
    tick(tmp_path, 'demo', ref, stamp=stamp + timedelta(seconds=302), executor=execute)
    assert len(calls) == 4
    cron = next_fire({'type': 'cron', 'cron': '0 3 * * *', 'timezone': 'Asia/Shanghai'}, stamp)
    assert cron > stamp


@pytest.mark.parametrize('mode', ['closed_loop', 'open_loop'])
def test_short_real_workload_rolls_chunks_and_keeps_parent_counts(tmp_path, mode):
    from iatest.evaluation.workload import run_workload
    with ProtocolReferenceAgent() as agent:
        store = assets(tmp_path, agent.url)
        spec = store.get('workload', 'order-soak-v1' if mode == 'closed_loop' else 'order-arrival-v1')
        # This checks rollover/accounting, not host throughput. Keep eight
        # arrivals while allowing durable evidence writes on small CI runners.
        scale = 10 if mode == 'open_loop' else 5
        spec.update(version='short-test', phases=[{'id': 'measure', 'duration_seconds': .8*scale, 'measurement': True, **({'users': 2} if mode == 'closed_loop' else {'tasks_per_second': 10/scale})}], think_seconds=0, max_inflight_remote=2)
        spec['trial_budget']['timeout_ms'] = 5000
        spec['chunk'] = {'admission_seconds': .12, 'max_trials': 4, 'plan_budget': {'timeout_seconds': 10, 'max_requests': 100, 'max_evidence_bytes': 1048576}}
        spec['session_budget'].update(timeout_seconds=30, max_trials=100, max_http_requests=1000)
        spec['capture']['window_seconds'] = 1
        store.import_asset('workload', spec)
        result = run_workload(tmp_path, 'demo', 'assets/agent/workloads/' + spec['id'] + '.json')
        assert result['lifecycle'] == 'completed', result
        assert result['trials_created'] >= 2 and len(result['chunks']) >= 2
        assert result['http_requests'] > result['trials_created']
        assert result['tool_attempts'] >= 2 * result['trials_created']
        assert result['pending_remote'] == 0
        assert result['cohort_success_rate'] == 1, json.dumps(result, ensure_ascii=False, indent=2)
        assert result['successful_tasks_per_second'] > 0
        if mode == 'open_loop':
            assert result['N_planned'] == 8
            assert result['N_offered'] <= result['N_planned']
            assert result['N_offered'] == result['trials_created'] + result['dropped_local']


def test_packaged_seeds_cli_and_web_workspace(tmp_path, monkeypatch):
    from iatest.cli import app
    from iatest.web.evaluation import render_evaluation
    store = EvaluationStore(tmp_path, 'demo')
    assert len(initialize(store)) == 20
    monkeypatch.setattr('iatest.evaluation.cli.workspace', lambda project: store)
    runner = CliRunner()
    assert runner.invoke(app, ['eval', '--help']).exit_code == 0
    response = runner.invoke(app, ['eval', 'preflight', 'assets/agent/suites/order-compare.json', '--project', 'demo'])
    assert response.exit_code == 0, response.output
    html = render_evaluation(tmp_path, 'demo', urlparse('/evaluation?project=demo'))
    assert 'view=setup' in html and 'view=assets' in html
    setup = render_evaluation(tmp_path, 'demo', urlparse('/evaluation?view=setup'))
    importing = render_evaluation(tmp_path, 'demo', urlparse('/evaluation?view=assets&mode=import'))
    assert '/actions/eval-configure-run' in setup and '/actions/eval-import' in importing
    assert '<textarea name="content"' not in importing and 'type="file"' in importing
    assert 'connection-enroll' not in html


def test_campaign_freezes_transitive_external_oracles(tmp_path):
    from iatest.application.campaigns import create_campaign, run_campaign
    with ProtocolReferenceAgent() as agent:
        store = assets(tmp_path, agent.url)
        store.engine.save_plan({'id': 'orders', 'kind': 'agent', 'spec': {'suite_ref': 'assets/agent/suites/order-compare.json'}, 'budget': {'timeout_seconds': 30}})
        manifest = create_campaign(tmp_path, 'demo', {'id': 'release', 'build': {'revision': 'A'}, 'nodes': [{'id': 'orders', 'plan_id': 'orders'}]})
        assert manifest['agent_manifests']
        oracle = store.get('oracle', 'ORDER-001')
        oracle['version'] = 'changed'
        oracle['graders'][0]['assertions'][0]['expected'] = 99
        store.import_asset('oracle', oracle)
        result = run_campaign(tmp_path, 'demo', 'release')
        assert result['verdict'] == 'passed', result


def test_new_official_claims_and_template_activate_together(tmp_path):
    from iatest.evaluation.candidates import activate
    store = assets(tmp_path, 'http://127.0.0.1:9999')
    template = store.get('metric_template', 'agent-core-v1')
    metric = template['metrics'][0]
    excerpt = 'Verifiable task outcome, tool use, safety and measurement methodology. Verifiable task outcome, tool use, safety and measurement methodology.'
    TemplateModel.output = {'metrics': [{**metric, 'source_claims': metric['source_claims'] + ['tau-current/measurement']}], 'summary': 'Current official citation', 'source_additions': [{'id': 'tau-current', 'url': 'https://github.com/sierra-research/tau2-bench', 'title': 'Current methodology', 'excerpt': excerpt, 'claims': [{'id': 'measurement', 'statement': 'Verifiable task outcome, tool use, safety and measurement methodology.'}]}]}
    # Preserve the full metric set, so citation updates are compatible.
    TemplateModel.output['metrics'] += template['metrics'][1:]
    result = refresh_template(tmp_path, 'demo', 'assets/agent/metric-templates/agent-core-v1.json', gateway_factory=TemplateModel, client_factory=Sources)
    assert result['state'] == 'validated'
    assert all(s['id'] != 'tau-current' for s in store.get('source_registry', 'agent-sources-v1')['sources'])
    assert activate(tmp_path, 'demo', result['id'])['state'] == 'activated'
    assert any(s['id'] == 'tau-current' for s in store.get('source_registry', 'agent-sources-v1')['sources'])
    assert 'tau-current/measurement' in store.get('metric_template', 'agent-core-v1')['metrics'][0]['source_claims']


def test_shared_hosting_does_not_establish_source_publisher(tmp_path):
    from iatest.evaluation.sources import publication_in_scope
    store = assets(tmp_path, 'http://127.0.0.1:9999')
    families = store.get('source_family', 'agent-families-v1')['families']
    assert publication_in_scope('https://github.com/sierra-research/tau2-bench/releases', families)
    assert not publication_in_scope('https://github.com/unrelated/fake-benchmark', families)
    assert publication_in_scope('https://arxiv.org/abs/2506.07982v2', families)
    assert not publication_in_scope('https://arxiv.org/abs/9999.12345', families)
