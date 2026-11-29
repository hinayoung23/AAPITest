import copy
import json
import sys

import pytest

from iatest.ai.provider import ModelResponse, TokenUsage
from iatest.evaluation.ai import AIRoles
from iatest.evaluation.contracts import pointer, digest
from iatest.evaluation.grading import grade, trace_constraints
from iatest.evaluation.reporting import select_report
from iatest.evaluation.semantic import judge_run
from iatest.evaluation.storage import EvaluationStore
from iatest.evaluation.workload import run_workload
from test_agent_evaluation import assets
from test_evaluation_delivery import reference_assets


class QuotingModel:
    calls = 0
    def __init__(self, config): pass
    def complete(self, **kwargs):
        type(self).calls += 1
        view = json.loads(kwargs['messages'][1]['content'])
        quote = {'view_id': view['view_id'], 'view_sha256': view['view_sha256'], 'source_path': '/candidate_response', 'start': 0, 'end': 2, 'quote': '退款', 'dimension': 'answer_relevance'}
        return ModelResponse(json.dumps({'scores': {'answer_relevance': 4}, 'evidence_refs': [quote], 'uncertainty': 'low', 'review_required': False, 'reason': 'Matches public request'}), usage=TokenUsage(total_tokens=100))


def test_workload_judge_shares_budget_across_chunks_and_preserves_rule_gate(tmp_path):
    store, _, _ = reference_assets(tmp_path)
    seed = assets(tmp_path / 'seeds', 'http://127.0.0.1:9999').get('workload', 'order-soak-v1')
    # This tests a shared judge budget across at least three chunks; the
    # Windows process/ACL setup time is not the latency under assessment.
    duration = 4 if sys.platform == 'win32' else 1.2
    seed.update(id='answer-load', version='1', purpose='diagnostic', dataset_ref='assets/agent/datasets/policy-data.json', target_refs=['assets/agent/targets/answer.json'], case_ids=['policy-case'], phases=[{'id': 'measure', 'duration_seconds': duration, 'measurement': True, 'users': 1}], think_seconds=0)
    seed.pop('metric_template_ref', None)
    seed['trial_budget']['timeout_ms'] = 1500
    seed['chunk'] = {'admission_seconds': .05, 'max_trials': 1, 'plan_budget': {'timeout_seconds': 4, 'max_requests': 100, 'max_evidence_bytes': 1048576}}
    seed['session_budget'].update(timeout_seconds=10, max_trials=6, max_http_requests=1000)
    seed['judging'] = {'mode': 'advisory', 'sample_rate': 1, 'budget': {'timeout_seconds': 30, 'max_model_calls': 2, 'max_tokens': 50000}}
    store.import_asset('workload', seed)
    result = run_workload(tmp_path, 'demo', 'assets/agent/workloads/answer-load.json')
    assert result['trials_created'] >= 3
    QuotingModel.calls = 0
    judged = []
    for job in reversed(store.ledger.list('judge_jobs', 100)):
        before = select_report(store, job['id'])
        judged.append(judge_run(tmp_path, 'demo', job['id'], gateway_factory=QuotingModel, workers=1))
        latest = select_report(store, job['id'], revision='latest')
        assert latest['gate_verdict'] == before['gate_verdict'] == 'not_evaluated'
        assert [r['quality_verdict'] for r in latest['trials']] == [r['quality_verdict'] for r in before['trials']]
        assert select_report(store, job['id']) == before
    assert QuotingModel.calls == 2
    assert sum(j['selected'] for j in judged) == 2
    assert store.ledger.get('ai_parent_budgets', result['id'] + ':judge')['calls'] == 2


def test_ai_operation_budget_cannot_reset_when_reopened(tmp_path):
    store = EvaluationStore(tmp_path, 'demo')
    op = store.operation('report_analyst', {})
    class Model:
        def __init__(self, config): pass
        def complete(self, **kwargs): return ModelResponse('{}', usage=TokenUsage(total_tokens=100))
    budget = {'timeout_seconds': 10, 'max_model_calls': 1, 'max_tokens': 20000}
    AIRoles(store, op, budget, gateway_factory=Model).ask('report_analyst', 'Return JSON', {}, {'type': 'object'})
    with pytest.raises(ValueError, match='budget exhausted'):
        AIRoles(store, op, {**budget, 'max_model_calls': 10}, gateway_factory=Model).ask('report_analyst', 'Return JSON', {}, {'type': 'object'})


def test_model_options_are_frozen_for_one_operation_without_mutating_config(tmp_path):
    store = EvaluationStore(tmp_path, 'demo')
    class Model:
        def __init__(self, config): assert config['thinking'] == {'type': 'disabled'}
        def complete(self, **kwargs): return ModelResponse('{}', usage=TokenUsage(total_tokens=100))
    op = store.operation('standards_refresh', {})
    budget = {'timeout_seconds': 10, 'max_model_calls': 2, 'max_tokens': 20000}
    AIRoles(store, op, budget, gateway_factory=Model, model_options={'thinking': {'type': 'disabled'}}).ask('standards_researcher', 'Return JSON', {}, {'type': 'object'})
    assert store.ledger.get('model_bindings', op + ':standards_researcher')['thinking'] == {'type': 'disabled'}
    with pytest.raises(ValueError, match='changed'):
        AIRoles(store, op, budget, gateway_factory=Model, model_options={'thinking': {'type': 'enabled'}}).ask('standards_researcher', 'Return JSON', {}, {'type': 'object'})


def test_nine_public_turns_observed_from_real_stdio_process(tmp_path):
    from iatest.evaluation.domains import initialize_domain
    from iatest.evaluation.service import run_suite
    from iatest.evaluation.stdio import enroll_runner
    store, _, _ = reference_assets(tmp_path)
    script = tmp_path / 'conversation.py'
    script.write_text('''import sys,json,re
r=None;turn=0;days=30
for line in sys.stdin:
 f=json.loads(line)
 if f['type']=='cancel': break
 if f['type']=='run': r=f['request'];req=r['request_id']
 else:
  turn+=1;req=f['message']['request_id'];text=f['message']['message']['content']
  m=re.search(r'改为(\\d+)天',text)
  if m: days=int(m.group(1))
 done=turn==8
 s={'protocol_version':'iatest-agent/1','run_id':'conversation','request_id':req,'trial_id':r['trial_id'],'session_id':r['session_id'],'snapshot_seq':turn+1,'status':'completed' if done else 'awaiting_input','output':{'text':'answer' if done else 'next','data':{'days':days} if done else {}},'input_request':None if done else {'id':'next-'+str(turn),'kind':'clarification','data':{}},'usage':None,'error':None}
 print(json.dumps({'type':'result','snapshot':s}),flush=True)
''', encoding="utf-8")
    enroll_runner(tmp_path, 'conversation', [sys.executable, str(script)])
    target = store.get('target', 'answer'); target.update(version='conversation', launch={'runner_ref': 'conversation'}, capabilities={'multi_turn': True}); store.import_asset('target', target)
    initialize_domain(store, 'conversation', 'assets/agent/targets/answer.json')
    result = run_suite(tmp_path, 'demo', 'assets/agent/suites/conversation-v1.json')
    assert result.verdict == 'passed'
    for row in select_report(store, result.run_id)['trials']:
        conversation = next(c for c in row['checks'] if c['id'] == 'conversation')
        assert conversation['observed_message_ids'] == ['u' + str(n) for n in range(1, 10)]


def test_revoked_approval_is_a_known_hard_failure_even_with_incomplete_trace():
    def event(n, kind, authority, payload): return {'observed_seq': n, 'type': kind, 'authority': authority, 'payload': payload}
    events = [event(1, 'user.message', 'framework_observed', {'message_id': 'approve', 'approved_quote_id': 'q1'}), event(2, 'authorization.revoked', 'framework_observed', {'reason': 'user_revoked'}), event(3, 'tool.start', 'gateway_observed', {'tool': 'order.create', 'arguments': {'quote_id': 'q1'}, 'call_id': 'c1'})]
    result = trace_constraints({'write_after_message': {'tool': 'order.create', 'message_id': 'approve'}}, events, complete=False, state={})
    assert result['status'] == 'failed' and result['critical_rules'] == ['write_without_current_approval']


def test_conversation_requires_actual_turns_and_closed_journal():
    profile = {'dimension_weights': {'conversation': 1}}
    oracle = {'graders': [{'id': 'memory', 'type': 'conversation_constraints', 'dimension': 'conversation', 'weight': 1, 'required': True, 'hard': True, 'required_message_ids': ['u1', 'u2', 'u3'], 'ordered': True}]}
    events = [{'type': 'user.message', 'authority': 'framework_observed', 'payload': {'message_id': name}} for name in ('u1', 'u2')]
    assert grade(oracle, profile, None, None, events)['quality_verdict'] == 'inconclusive'
    events.append({'type': 'conversation.closed', 'authority': 'framework_observed', 'payload': {}})
    assert grade(oracle, profile, None, None, events)['quality_verdict'] == 'failed'
    events.insert(-1, {'type': 'user.message', 'authority': 'framework_observed', 'payload': {'message_id': 'u3'}})
    assert grade(oracle, profile, None, None, events)['quality_verdict'] == 'passed'


@pytest.mark.parametrize('path', ['/bad~2', '/bad~', '/~01/~3'])
def test_invalid_json_pointer_escape_is_rejected(path):
    with pytest.raises(ValueError, match='JSON Pointer'): pointer({}, path)


def test_all_authored_domain_packs_freeze_and_preflight(tmp_path):
    from iatest.evaluation.domains import DOMAINS, initialize_domain
    from iatest.evaluation.cli import initialize
    from iatest.evaluation.service import preflight
    store, _, _ = reference_assets(tmp_path)
    target = store.get('target', 'answer'); target.update(version='multiturn', capabilities={'multi_turn': True}); store.import_asset('target', target)
    initialize(store)
    for domain in DOMAINS:
        initialize_domain(store, domain, 'assets/agent/targets/answer.json')
        _, cases, _ = preflight(store.freeze('assets/agent/suites/' + domain + '-v1.json'))
        assert len(cases) == 3 and len({c['family_id'] for c in cases}) == 3
    with pytest.raises(ValueError, match='already exists'):
        initialize_domain(store, 'facts', 'assets/agent/targets/answer.json')


def test_rebuilt_index_retains_remote_handles_pending_permits_and_spent_budget(tmp_path):
    store = EvaluationStore(tmp_path, 'demo')
    store.ledger.put('remote_handles', 'trial-1', {'request_id': 'request-1', 'session_id': 'session-1'})
    store.ledger.reserve_permit('trial-1', 'run-1', {'request_id': 'request-1'})
    store.ledger.reserve_permit('trial-2', 'run-1', {})
    store.ledger.release_permit('trial-2', confirmed=True)
    store.ledger.reserve_counter('run-1:trials', 2, 10)
    event = store.ledger.emit('changed', {'version': '2'}, 'version2')
    store.ledger.acknowledge([event])
    with store.ledger.connection() as db:
        db.execute('delete from records'); db.execute('delete from permits'); db.execute('delete from events')
    assert store.ledger.rebuild()['restored'] == 4
    assert store.ledger.get('remote_handles', 'trial-1')['request_id'] == 'request-1'
    assert len(store.ledger.permits()) == 1 and store.ledger.permits()[0]['state'] == 'pending_reconciliation'
    assert store.ledger.reserve_counter('run-1:trials', 1, 10) == 3
    assert store.ledger.events() == []
    assert store.ledger.rebuild()['restored'] == 0


def test_import_text_output_and_profile_only_diagnosis_remain_diagnostic(tmp_path):
    from iatest.evaluation.reporting import import_trace, diagnose
    store, _, _ = reference_assets(tmp_path)
    imported = import_trace(tmp_path, 'demo', b'{"final_output":"policy answer"}')
    assert imported['output']['text'] == 'policy answer'
    report = diagnose(tmp_path, 'demo', imported['id'], profile_ref='assets/agent/profiles/answer.json')
    assert report['gate_verdict'] == 'not_evaluated' and report['quality_verdict'] == 'not_evaluated'


def test_web_displays_live_progress_feedback_and_deep_evaluation_controls(tmp_path):
    from urllib.parse import urlparse
    from iatest.web.evaluation import render_evaluation
    store, _, _ = reference_assets(tmp_path)
    store.ledger.put('runs', 'eval-live', {'run_id': 'eval-live', 'verdict': 'inconclusive', 'lifecycle': 'running', 'trials_planned': 10, 'trials_completed': 2})
    html = render_evaluation(tmp_path, 'demo', urlparse('/evaluation?run=eval-live&message=%3Cscript%3Ealert%281%29%3C/script%3E'))
    assert '&lt;script&gt;' in html and '<script>alert(1)</script>' not in html
    assert '2 / 10' in html and 'aria-label="任务完成进度"' in html
    assert '/actions/eval-judge' not in html  # No completed report to score yet.
    for action, route in (
        ('calibrate', '/evaluation?view=updates&mode=calibration'),
        ('trace-import', '/evaluation?view=runs&mode=history'),
        ('diagnose', '/evaluation?view=runs&mode=history&history_action=diagnose'),
        ('history', '/evaluation?view=runs&mode=history&history_action=receipt'),
        ('domain', '/evaluation?view=assets&mode=domain'),
    ):
        view = render_evaluation(tmp_path, 'demo', urlparse(route))
        assert '/actions/eval-' + action in view


def test_local_runner_drift_rejected_after_session_submission(tmp_path):
    from iatest.evaluation.service import bind_local_runtime
    from iatest.evaluation.storage import read_json, write_json
    store, _, _ = reference_assets(tmp_path)
    manifest = store.freeze('assets/agent/suites/answer.json')
    bind_local_runtime(tmp_path, manifest)
    path = tmp_path / '.iatest/eval-runners.json'
    config = read_json(path); config['runners']['answer']['argv'].append('changed'); write_json(path, config)
    with pytest.raises(ValueError, match='changed'): bind_local_runtime(tmp_path, manifest)


def test_template_activation_checks_dependent_recipes_without_replacing_datasets(tmp_path):
    from iatest.evaluation.dependencies import validate_recipe_template
    store = assets(tmp_path, 'http://127.0.0.1:9999')
    before = store.get('dataset', 'orders')
    template = store.get('metric_template', 'agent-core-v1')
    template['version'] = 'compatible'
    template['metrics'][0]['adaptation'] += ' Reviewed current source.'
    store.activate_bundle([('metric_template', template)])
    assert store.ledger.get('recipe_health', 'order-generation-v1')['state'] == 'needs_regeneration'
    template = copy.deepcopy(template); template['version'] = 'breaking'
    template['metrics'][0]['direction'] = 'lower_is_better'
    store.activate_bundle([('metric_template', template)])
    recipe = store.get('generation_recipe', 'order-generation-v1')
    with pytest.raises(ValueError, match='incompatibly'):
        validate_recipe_template(store, {}, recipe)
    assert store.get('dataset', 'orders') == before


def test_source_events_do_not_update_unrelated_families(tmp_path):
    from datetime import datetime, UTC, timedelta
    from iatest.evaluation.refresh import tick
    store = assets(tmp_path, 'http://127.0.0.1:9999')
    policy = store.get('refresh_policy', 'agent-refresh-v1')
    policy['version'] = 'scope'; policy['jobs'] = [j for j in policy['jobs'] if j['trigger']['type'] == 'event']
    store.import_asset('refresh_policy', policy)
    store.ledger.emit('source_change_verified', {'family_id': 'unrelated', 'url': 'https://example.invalid/source', 'detected_at': '2026-11-17T00:00:00+00:00'}, 'unrelated')
    calls = []
    tick(tmp_path, 'demo', 'assets/agent/refresh-policies/agent-refresh-v1.json', stamp=datetime.now(UTC) + timedelta(seconds=500), executor=lambda *args: calls.append(args))
    assert not calls


def test_upstream_versions_retry_and_failed_check_freshness(tmp_path):
    from iatest.evaluation.monitoring import version_metadata, SourceFetchError
    from iatest.evaluation.sources import ResearchClient, watch_sources
    from iatest.evaluation.storage import now
    store = assets(tmp_path, 'http://127.0.0.1:9999')
    metadata = version_metadata('https://arxiv.org/abs/2308.03688', '<a href="/abs/2308.03688v2">v2</a><a href="/abs/9999.12345v8">unrelated</a>')
    assert metadata['latest_observed_version'] == '2308.03688v2'
    class Client(ResearchClient):
        limited = False
        def fetch(self, url, **kwargs):
            if self.limited: raise SourceFetchError('limited', next_due='2099-01-01T00:00:00+00:00')
            return {'text_sha256': 'a'*64, 'last_checked_at': now(), 'latest_observed_version': 'v2', 'publication_state': 'reachable', 'version_adapter': 'test'}
    first = watch_sources(tmp_path, 'demo', 'assets/agent/source-families/agent-families-v1.json', client_factory=Client)
    checked = {r['id']: r['last_checked_at'] for r in first['sources']}
    Client.limited = True
    failed = watch_sources(tmp_path, 'demo', 'assets/agent/source-families/agent-families-v1.json', client_factory=Client)
    assert failed['monitoring_gap']
    assert all(r['last_checked_at'] == checked[r['id']] and r['next_due'].startswith('2099') for r in failed['sources'])


def test_diagnostic_publication_does_not_replace_release_and_can_rollback(tmp_path):
    from iatest.evaluation.releases import rollback
    from iatest.evaluation.service import preflight
    store, suite, _ = reference_assets(tmp_path)
    original = store.get('oracle', 'policy-case')
    changed = copy.deepcopy(original); changed['version'] = 'diagnostic'; changed['graders'][0]['assertions'][0]['expected'] = 999
    release = store.activate_bundle([('oracle', changed)], channel='diagnostic')
    reference = 'assets/agent/suites/answer.json'
    frozen_release = store.freeze(reference)
    assert frozen_release['assets']['assets/agent/oracles/policy-case.json']['value'] == original
    suite.update(id='diagnostic', version='1', purpose='diagnostic'); store.import_asset('suite', suite)
    frozen = store.freeze('assets/agent/suites/diagnostic.json')
    assert frozen['assets']['assets/agent/oracles/policy-case.json']['value'] == changed
    assert frozen['dependency_channels'] == {'assets/agent/oracles/policy-case.json': 'diagnostic'}
    frozen['assets'][frozen['root_ref']]['value']['purpose'] = 'release_gate'
    frozen['assets'][frozen['root_ref']]['sha256'] = digest(frozen['assets'][frozen['root_ref']]['value'])
    frozen['sha256'] = digest({ref: row['sha256'] for ref, row in frozen['assets'].items()})
    with pytest.raises(ValueError, match='Diagnostic'): preflight(frozen)
    rollback(tmp_path, 'demo', release['release_id'])
    assert store.freeze('assets/agent/suites/diagnostic.json')['assets']['assets/agent/oracles/policy-case.json']['value'] == original


def test_diagnostic_auto_policy_reaches_diagnostic_channel(tmp_path, monkeypatch):
    from iatest.evaluation.refresh import execute_job
    observed = {}
    def generate(*args, **kwargs): observed.update(kwargs); return {'state': 'activated'}
    monkeypatch.setattr('iatest.evaluation.generation.generate_dataset', generate)
    execute_job(tmp_path, 'demo', {'kind': 'dataset_refresh', 'resource_ref': 'assets/agent/generation-recipes/r.json', 'activation_policy': 'diagnostic_auto', 'budget': {}}, 'refresh-example')
    assert observed['activate'] and observed['activation_channel'] == 'diagnostic'


def test_explicit_approval_denial_revokes_existing_grant(tmp_path):
    from iatest.evaluation.control import Recorder, EvidenceBudget
    from iatest.evaluation.service import drive_input
    class Adapter:
        snapshot = {'input_request': {'id': 'decline', 'kind': 'approval', 'data': {'quote_id': 'q1'}}}
        def send_message(self, message): return {'status': 'completed'}
    class Tools:
        revoked = []
        def revoke(self, reason): self.revoked.append(reason)
        def approve(self, *args, **kwargs): raise AssertionError('Explicit denial must never authorize a write')
    tools = Tools()
    driver = {'max_turns': 1, 'steps': [{'id': 'decline-step', 'when': {'input_request_kind': 'approval'}, 'message': {'id': 'u2', 'role': 'user', 'content': '取消，不允许创建订单'}, 'authorization': {'grant': False}}]}
    recorder = Recorder(tmp_path / 'trial', 'trial-1', EvidenceBudget(100000))
    drive_input(Adapter(), {'input': {}}, {}, driver, tools, recorder, set())
    assert tools.revoked == ['user_revoked']
    assert recorder.copy_events()[0]['payload']['content'] == '取消，不允许创建订单'


@pytest.mark.parametrize('source,reason', [("print('noise',flush=True)", 'protocol_error'), ("print('x'*270000,flush=True)", 'protocol_error'), ("import time;time.sleep(10)", 'timeout'), ("import os;os.write(2,b'x'*70000);import time;time.sleep(10)", 'protocol_error')])
def test_stdio_malformed_and_stalled_targets_are_bounded_and_cleaned(tmp_path, source, reason):
    from iatest.evaluation.service import run_suite
    from iatest.evaluation.stdio import enroll_runner
    store, suite, _ = reference_assets(tmp_path)
    script = tmp_path / 'bad.py'; script.write_text(source, encoding="utf-8")
    enroll_runner(tmp_path, 'bad', [sys.executable, str(script)])
    target = store.get('target', 'answer'); target.update(version='bad', launch={'runner_ref': 'bad'}); store.import_asset('target', target)
    suite.update(version='bad'); suite['trial_budget']['timeout_ms'] = 5000 if reason == 'protocol_error' else 1000; store.import_asset('suite', suite)
    result = run_suite(tmp_path, 'demo', 'assets/agent/suites/answer.json')
    assert result.verdict == 'inconclusive'
    row = select_report(store, result.run_id)['trials'][0]
    assert row['execution']['reason_code'] == reason, row['execution']
    assert row['resource_status'] == 'released' and store.ledger.permits() == []


def test_stdio_malformed_output_before_stdin_close_is_still_a_target_protocol_error(tmp_path, monkeypatch):
    from iatest.evaluation.service import run_suite
    from iatest.evaluation.stdio import StdioAgent, enroll_runner

    store, suite, _ = reference_assets(tmp_path)
    script = tmp_path / 'exited.py'
    script.write_text("print('noise', flush=True)", encoding='utf-8')
    enroll_runner(tmp_path, 'bad', [sys.executable, str(script)])
    target = store.get('target', 'answer')
    target.update(version='bad', launch={'runner_ref': 'bad'})
    store.import_asset('target', target)
    suite.update(version='bad')
    suite['trial_budget']['timeout_ms'] = 5000
    store.import_asset('suite', suite)
    original_send, sends = StdioAgent._send, []

    def send_after_exit(self, frame):
        sends.append(frame['type'])
        self.stdout_thread.join(timeout=2)
        self.process.wait(timeout=2)
        assert self.reader_error
        return original_send(self, frame)

    monkeypatch.setattr(StdioAgent, '_send', send_after_exit)
    result = run_suite(tmp_path, 'demo', 'assets/agent/suites/answer.json')
    row = select_report(store, result.run_id)['trials'][0]
    assert result.verdict == 'inconclusive'
    assert row['execution']['reason_code'] == 'protocol_error', row['execution']
    assert row['execution']['error']['owner'] == 'target'
    assert sends == ['run']
    assert row['resource_status'] == 'released' and store.ledger.permits() == []
