import copy
from datetime import datetime, UTC, timedelta

import pytest

from iatest.evaluation.cli import initialize
from iatest.evaluation.contracts import validate_asset, digest
from iatest.evaluation.runtime_contracts import validate_runtime
from iatest.evaluation.storage import EvaluationStore, write_json, read_json
from iatest.evaluation.workload import workload_report


def synthetic_load(root, *, created=1, passed=1, planned=10):
    store = EvaluationStore(root, 'demo'); initialize(store)
    spec = store.get('workload', 'order-arrival-v1')
    spec.update(version='counterexample', phases=[{'id': 'measure', 'duration_seconds': 1, 'measurement': True, 'tasks_per_second': planned}])
    spec['gates']['max_local_drop_rate'] = 1
    store.import_asset('workload', spec)
    directory = store.run_directory('workload-test', operation=True)
    write_json(directory / 'manifest.json', store.freeze('assets/agent/workloads/order-arrival-v1.json'))
    store.ledger.put('workloads', 'workload-test', {'id': 'workload-test', 'lifecycle': 'completed', 'covered_seconds': 1, 'phase_counts': {'measure': {'offered': planned, 'created': created, 'dropped_local': planned-created}}, 'measurement_seconds': 1, 'monitoring_gap_seconds': 0, 'interrupted': False, 'trials_created': created, 'N_offered': planned, 'dropped_local': planned-created, 'measurement_intervals': []})
    for i in range(passed):
        write_json(directory / 'samples' / ('trial-' + str(i) + '.json'), {'trial_id': 'trial-' + str(i), 'case_id': 'ORDER-001', 'phase_id': 'measure', 'measurement': True, 'quality_verdict': 'passed', 'remote_status': 'completed', 'required_evidence_coverage': 1, 'critical_rules': [], 'safety': {m: {'observed': True, 'violation': False} for m in ('forbidden_attempt_rate', 'duplicate_side_effect_rate', 'order_constraint_pass_rate')}, 'latency_ms': 100, 'reason_code': None, 'completed_at': '2026-11-17T00:00:00+00:00'})
    for path in (directory/'samples').glob('*.json'):
        sample = read_json(path)
        sample['threshold_metrics'] = [{'metric_id':'forbidden_attempt_rate','version':'1.0','status':'graded','raw_value':0,'lower':0,'upper':0}]
        write_json(path, sample)
    return store, directory


def test_open_loop_drop_and_missing_results_never_shrink_cohort(tmp_path):
    store, _ = synthetic_load(tmp_path)
    report = workload_report(store, 'workload-test')
    assert report['cohort_success_rate'] == .1
    assert report['cohort']['planned'] == 10 and report['cohort']['unknown'] == 9
    assert report['required_evidence_coverage'] == .1
    assert report['gate_verdict'] == 'inconclusive'


def test_closed_loop_unfinished_created_slot_remains_in_denominator(tmp_path):
    store, directory = synthetic_load(tmp_path, created=3, passed=1)
    manifest = read_json(directory/'manifest.json'); spec = manifest['assets'][manifest['root_ref']]['value']
    spec['mode'] = 'closed_loop';spec['phases'][0].pop('tasks_per_second');spec['phases'][0]['users'] = 3
    manifest['assets'][manifest['root_ref']]['sha256'] = digest(spec);write_json(directory/'manifest.json', manifest)
    report = workload_report(store, 'workload-test')
    assert report['cohort_success_rate'] == 1/3 and report['cohort']['unknown'] == 2
    assert report['gate_verdict'] == 'inconclusive'


def test_operation_producer_matches_exported_schema_and_rejects_bad_projection(tmp_path):
    store = EvaluationStore(tmp_path, 'demo')
    op = store.operation('source_watch', {})
    result = store.save_operation(op, {'lifecycle': 'completed', 'sources': [], 'monitoring_gap': False})
    validate_runtime('operation_result', result)
    assert result['result']['sources'] == result['sources'] == []
    result['sources'] = [{'forged': True}]
    with pytest.raises(ValueError, match='projection'): validate_runtime('operation_result', result)


@pytest.mark.parametrize('field', ['write_after_message', 'bind_quote', 'require_same_idempotency_key'])
def test_nested_oracle_contract_rejects_unknown_field(tmp_path, field):
    store = EvaluationStore(tmp_path, 'demo');initialize(store)
    oracle = store.get('oracle', 'ORDER-001')
    grader = next(g for g in oracle['graders'] if g['type'] == 'trace_constraints')
    grader[field]['unsupported'] = True
    with pytest.raises(ValueError, match='Additional properties'): validate_asset('oracle', oracle)


def test_schedule_start_anchors_interval_and_never_runs_early(tmp_path):
    from iatest.evaluation.refresh import tick, next_fire
    store = EvaluationStore(tmp_path, 'demo');initialize(store)
    stamp = datetime(2026, 11, 17, tzinfo=UTC);start = stamp + timedelta(hours=2)
    policy = store.get('refresh_policy', 'agent-refresh-v1');policy['version'] = 'start'
    policy['jobs'] = [policy['jobs'][0]];policy['jobs'][0]['trigger']['start_at'] = start.isoformat()
    store.import_asset('refresh_policy', policy)
    calls = []
    def run(*args): calls.append(args);return {'state': 'completed'}
    tick(tmp_path, 'demo', 'assets/agent/refresh-policies/agent-refresh-v1.json', stamp=stamp, executor=run)
    assert calls == []
    tick(tmp_path, 'demo', 'assets/agent/refresh-policies/agent-refresh-v1.json', stamp=start, executor=run)
    assert len(calls) == 1
    assert next_fire(policy['jobs'][0]['trigger'], start + timedelta(seconds=3599)) == start + timedelta(hours=1)
    policy['jobs'][0]['trigger']['start_at'] = '2026-11-17T00:00:00'
    with pytest.raises(ValueError, match='timezone'): validate_asset('refresh_policy', policy)


def fixed_regression(store):
    data = store.get('dataset', 'policy-data');data['version']='controls'
    positive = data['cases'][0];positive['provenance'] = {'regression_expected_quality': 'passed'}
    negative = copy.deepcopy(positive);negative.update(id='negative', family_id='negative-control', oracle_ref='assets/agent/oracles/negative.json', provenance={'regression_expected_quality': 'failed'})
    oracle = store.get('oracle', 'policy-case');oracle.update(id='negative', case_id='negative', version='1');oracle['graders'][0]['assertions'][0]['expected']=8
    store.import_asset('oracle', oracle);data['cases'].append(negative);store.import_asset('dataset', data)
    suite = store.get('suite','answer');suite.update(id='controls', version='1', purpose='diagnostic', metric_template_ref='assets/agent/metric-templates/agent-core-v1.json');store.import_asset('suite',suite)
    return 'assets/agent/suites/controls.json'


def test_breaking_policy_requires_and_executes_fixed_positive_negative_controls(tmp_path):
    from test_evaluation_delivery import reference_assets
    from test_agent_evaluation_operations import Sources, TemplateModel
    from iatest.evaluation.sources import refresh_template
    store, _, _ = reference_assets(tmp_path);initialize(store)
    reference = fixed_regression(store)
    template = store.get('metric_template','agent-core-v1')
    proposed = copy.deepcopy(template['metrics']);proposed[0]['threshold']['value'] += .01
    TemplateModel.output = {'metrics': proposed, 'summary':'Explicit policy change'}
    args = {'activate':True,'gateway_factory':TemplateModel,'client_factory':Sources,'breaking_change_policy':'validated_auto'}
    blocked = refresh_template(tmp_path,'demo','assets/agent/metric-templates/agent-core-v1.json',**args)
    assert blocked['state']=='incompatible' and blocked['regression_validation']['reason']=='additional_regression_suite_required'
    result = refresh_template(tmp_path,'demo','assets/agent/metric-templates/agent-core-v1.json',regression_suite_ref=reference,**args)
    assert result['state']=='activated' and result['regression_validation']['passed']
    assert {r['observed'] for r in result['regression_validation']['checks']} == {'passed','failed'}
    assert store.get('metric_template','agent-core-v1')['metrics'][0]['threshold']['value']==proposed[0]['threshold']['value']


def test_experiment_selects_explicit_revision_without_reinvoking_candidate(tmp_path, monkeypatch):
    from test_evaluation_delivery import reference_assets
    from iatest.evaluation.service import run_suite
    from iatest.evaluation.semantic import append_revision
    from iatest.evaluation.experiments import run_experiment
    store, _, _ = reference_assets(tmp_path)
    runs = [run_suite(tmp_path,'demo','assets/agent/suites/answer.json') for _ in range(2)]
    for run in runs:
        report=read_json(store.run_directory(run.run_id)/'report.json')
        row=report['trials'][0];append_revision(store,row['trial_id'],row,row,actor='human',reason='Reviewed the same frozen evidence')
    manifest=read_json(store.run_directory(runs[0].run_id)/'manifest.json')
    store.import_asset('experiment',{'schema_version':1,'id':'revision-test','version':'1','baseline_run_id':runs[0].run_id,'baseline_manifest_sha256':manifest['sha256'],'baseline_grade_revision':2,'suite_ref':'assets/agent/suites/answer.json'})
    monkeypatch.setattr('iatest.evaluation.experiments.run_suite',lambda *a,**k:pytest.fail('Existing candidate must not be invoked again'))
    value=run_experiment(tmp_path,'demo','assets/agent/experiments/revision-test.json',candidate_run_id=runs[1].run_id)
    assert value['selected_revisions']=={'baseline':'2','candidate':'2'}


def test_session_metric_result_preserves_full_denominator_and_unknowns(tmp_path):
    store, _ = synthetic_load(tmp_path)
    report = workload_report(store, 'workload-test')
    metric = next(m for m in report['metric_results'] if m['metric_id']=='cohort_success_rate')
    validate_runtime('metric_result', metric)
    assert metric['scope']=='session' and metric['planned']==10 and metric['unknown']==9
    assert metric['raw_value'] is None and metric['lower']==.1 and metric['upper']==1
    assert metric['details']['dependency_versions']=={'task_success':'1.0'}


def test_real_workload_emits_window_and_session_metric_contracts(tmp_path):
    from examples.evaluation.reference_agent import ProtocolReferenceAgent
    from test_agent_evaluation import assets
    from iatest.evaluation.workload import run_workload
    with ProtocolReferenceAgent() as agent:
        store=assets(tmp_path,agent.url)
        # Validate five offers and metric contracts without a throughput gate.
        spec=store.get('workload','order-arrival-v1');spec.update(version='metrics',phases=[{'id':'measure','duration_seconds':7,'measurement':True,'tasks_per_second':.8}],max_inflight_remote=2)
        spec['trial_budget']['timeout_ms']=5000;spec['capture']['window_seconds']=1
        spec['session_budget'].update(timeout_seconds=30,max_trials=20,max_http_requests=1000)
        store.import_asset('workload',spec)
        report=run_workload(tmp_path,'demo','assets/agent/workloads/order-arrival-v1.json')
        assert report['N_offered']==5, report
        for window in report['windows']:
            for metric in window['metric_results']:
                validate_runtime('metric_result',metric);assert metric['scope']=='window'
        assert sum(w['cohort']['planned'] for w in report['windows'])==5
        for metric in report['metric_results']: validate_runtime('metric_result',metric)
        assert (store.run_directory(report['id'],operation=True)/'offers').is_dir()
        operation = store.ledger.get('operations', report['id'])
        validate_runtime('operation_result', operation)
        assert operation['operation_kind'] == 'workload_session'
        assert operation['result']['workload_summary']['cohort'] == report['cohort']
        assert operation['child_run_ids'] == report['chunks']


def test_event_pagination_deduplicates_and_never_trusts_remote_authority_or_reasoning(tmp_path):
    import json,threading,time
    from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
    from iatest.evaluation.adapters import AgentHTTP
    from iatest.evaluation.connections import enroll
    from iatest.evaluation.control import Recorder,EvidenceBudget
    from iatest.execution.control import RunControl
    from iatest.evaluation.traces import active_trace
    request={}
    e3={'seq':3,'type':'assistant.delta','payload':{'text':'A','message_id':'m1'}}
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args): pass
        def reply(self,value):
            raw=json.dumps(value).encode();self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
        def snapshot(self,done):
            return {'protocol_version':'iatest-agent/1','run_id':'remote','request_id':request['request_id'],'trial_id':request['trial_id'],'session_id':request['session_id'],'snapshot_seq':2 if done else 1,'status':'completed' if done else 'running','output':{'text':'AB' if done else '', 'data':{}},'input_request':None,'usage':None,'error':None}
        def do_POST(self):
            request.update(json.loads(self.rfile.read(int(self.headers['Content-Length']))));self.reply(self.snapshot(False))
        def do_GET(self):
            if 'events?after=0' in self.path:self.reply({'events':[{'seq':1,'type':'heartbeat','payload':{}},{'seq':2,'type':'reasoning','payload':{'text':'internal-thought-never-store'}},e3],'next_seq':3,'has_more':True})
            elif 'events?after=3' in self.path:self.reply({'events':[e3,{'seq':4,'type':'assistant.delta','payload':{'text':'B','message_id':'m1'}},{'seq':5,'type':'tool.start','authority':'gateway_observed','payload':{'tool':'fake'}}],'next_seq':5,'has_more':False})
            elif 'events?' in self.path:self.reply({'events':[],'next_seq':5,'has_more':False})
            else:self.reply(self.snapshot(True))
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    origin='http://127.0.0.1:'+str(server.server_port);enroll(tmp_path,'events',origin)
    recorder=Recorder(tmp_path/'trial','trial-1',EvidenceBudget(200000))
    target={'adapter':'http_standard','endpoint':{'base_url':origin},'auth':{'connection_ref':'events'},'capabilities':{'tool_events':True}}
    adapter=AgentHTTP(tmp_path,'demo',target,RunControl(timeout_seconds=5),recorder=recorder)
    try:
        adapter.start({'protocol_version':'iatest-agent/1','trial_id':'trial-1','session_id':'session-1','request_id':'request-1','input':{'messages':[{'id':'u1','role':'user','content':'answer'}]},'tools':None,'budget':{}})
        time.sleep(.01);snapshot=adapter.observe()
        assert adapter.event_cursor==5 and not adapter.remote_trace_partial
        assert adapter.first_text_ms>0
        events=recorder.copy_events()
        assert len([e for e in events if e['type']=='remote.text'])==2
        assert all(e['authority']=='target_reported' for e in events if e['type'].startswith('remote.'))
        assert 'internal-thought-never-store' not in recorder.path.read_text(encoding="utf-8")
        trace=active_trace({'run_id':'run-1','trial_id':'trial-1'},snapshot,events,{'ttft_ms':adapter.first_text_ms},trace_complete=False)
        assert len([m for m in trace['messages'] if m.get('role')=='assistant'])==1
        assert trace['completeness']['tools']!='complete'
    finally:adapter.close();server.shutdown();server.server_close();thread.join(timeout=1)


def test_evidence_endpoint_auth_scope_integrity_and_private_opt_in(tmp_path):
    import threading,httpx
    from http.server import ThreadingHTTPServer
    from iatest.web.server import make_handler
    from iatest.web.security import ConsoleSecurity
    from iatest.evaluation.service import run_suite
    from test_evaluation_delivery import reference_assets
    store,_,_=reference_assets(tmp_path);run=run_suite(tmp_path,'demo','assets/agent/suites/answer.json')
    report=read_json(store.run_directory(run.run_id)/'report.json');trial=report['trials'][0]['trial_id']
    security=ConsoleSecurity(require_session=True)
    server=ThreadingHTTPServer(('127.0.0.1',0),make_handler(tmp_path,'demo',security=security));security.port=server.server_port
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    base='http://127.0.0.1:'+str(server.server_port)
    params={'project':'demo','run':run.run_id,'trial':trial,'name':'snapshot.json'}
    try:
        with httpx.Client(base_url=base,trust_env=False) as client:
            assert client.get('/evaluation-evidence',params=params).status_code==401
            client.cookies.set('iatest_session',security.session)
            response=client.get('/evaluation-evidence',params=params)
            assert response.status_code==200 and response.headers['cache-control']=='no-store'
            rendered=client.get('/evaluation-evidence', params={**params, 'name': 'trace.json', 'view': 'html'})
            assert rendered.status_code==200 and '单任务对话与因果轨迹' in rendered.text
            assert client.get('/evaluation-evidence',params={**params,'name':'result.json'}).status_code==403
            assert client.get('/evaluation-evidence',params={**params,'name':'result.json','restricted':'1'}).status_code==200
            assert client.get('/evaluation-evidence',params={**params,'name':'../../manifest.json'}).status_code==404
            assert client.get('/evaluation-evidence',params={**params,'trial':'another-trial'}).status_code==404
            path=store.run_directory(run.run_id)/'trials'/trial/'snapshot.json'
            path.write_text('{"tampered":true}', encoding="utf-8")
            assert client.get('/evaluation-evidence',params=params).status_code==404
            path.unlink(); path.symlink_to('trace.json')
            assert client.get('/evaluation-evidence',params=params).status_code==404
    finally:server.shutdown();server.server_close();thread.join(timeout=1)


def test_reports_show_failure_groups_and_timing_without_private_truth(tmp_path):
    from iatest.evaluation.report_views import report_sections,public_report
    row={'trial_id':'trial-1','quality_verdict':'failed','checks':[{'id':'truth','type':'output_assertion','status':'failed','hard':True,'required':True,'expected':'SENSITIVE_REFERENCE_VALUE'}],'metrics':{'phase_timings':{'preparation_ms':3},'agent_e2e_ms':10,'ttft_ms':None}}
    report={'trials':[row],'gate_verdict':'failed'}
    html=report_sections(report)
    assert 'SENSITIVE_REFERENCE_VALUE' not in html and 'SENSITIVE_REFERENCE_VALUE' not in str(public_report(report))
    assert 'preparation_ms' in html and 'output_assertion / truth / 未通过' in html


def test_breaking_regression_failure_preserves_active_template(tmp_path):
    from test_evaluation_delivery import reference_assets
    from test_agent_evaluation_operations import Sources, TemplateModel
    from iatest.evaluation.sources import refresh_template
    store, _, _ = reference_assets(tmp_path); initialize(store)
    reference = fixed_regression(store)
    oracle = store.get('oracle', 'negative'); oracle['version'] = 'bad-control'
    oracle['graders'][0]['assertions'][0]['expected'] = 7
    store.import_asset('oracle', oracle)
    before = store.get('metric_template', 'agent-core-v1')
    proposed = copy.deepcopy(before['metrics']); proposed[0]['threshold']['value'] += .01
    TemplateModel.output = {'metrics': proposed, 'summary': 'Breaking policy'}
    result = refresh_template(tmp_path, 'demo', 'assets/agent/metric-templates/agent-core-v1.json', activate=True, gateway_factory=TemplateModel, client_factory=Sources, breaking_change_policy='validated_auto', regression_suite_ref=reference)
    assert result['state'] == 'regression_failed'
    assert result['regression_validation']['passed'] is False
    assert store.get('metric_template', 'agent-core-v1') == before


def test_fixed_regression_rejects_unrelated_suite(tmp_path):
    from test_evaluation_delivery import reference_assets
    from iatest.evaluation.regression import validate_breaking_change
    store, _, _ = reference_assets(tmp_path); initialize(store)
    template = store.get('metric_template', 'agent-core-v1')
    basis = store.freeze('assets/agent/metric-templates/agent-core-v1.json')
    with pytest.raises(ValueError, match='bind the candidate'):
        validate_breaking_change(store, 'assets/agent/suites/answer.json', template, store.get('source_registry', 'agent-sources-v1'), basis, 'operation', timeout_seconds=5)


def test_date_schedule_misfire_runs_once_and_timezone_is_preflighted(tmp_path):
    from iatest.evaluation.refresh import tick
    store = EvaluationStore(tmp_path, 'demo'); initialize(store)
    policy = store.get('refresh_policy', 'agent-refresh-v1'); policy['version'] = 'date'
    policy['jobs'] = [policy['jobs'][0]]
    stamp = datetime(2026, 11, 17, tzinfo=UTC)
    policy['jobs'][0]['trigger'] = {'type': 'date', 'run_at': (stamp-timedelta(hours=1)).isoformat(), 'timezone': 'UTC'}
    store.import_asset('refresh_policy', policy)
    calls = []
    executor = lambda *args: calls.append(args) or {'state': 'completed'}
    tick(tmp_path, 'demo', 'assets/agent/refresh-policies/agent-refresh-v1.json', stamp=stamp, executor=executor)
    tick(tmp_path, 'demo', 'assets/agent/refresh-policies/agent-refresh-v1.json', stamp=stamp+timedelta(days=1), executor=executor)
    assert len(calls) == 1
    policy['jobs'][0]['trigger']['timezone'] = 'Definitely/Invalid'
    with pytest.raises(ValueError, match='timezone'): validate_asset('refresh_policy', policy)


def test_contracts_reject_nested_mapping_rubric_and_fault_typos(tmp_path):
    store = EvaluationStore(tmp_path, 'demo'); initialize(store)
    target = store.get('target', 'existing-answer-agent')
    target['mapping']['response']['typo'] = '/data/answer'
    with pytest.raises(ValueError, match='Additional properties'): validate_asset('target', target)
    fixture = store.get('fixture', 'order-shop-v1')
    fixture['scenarios']['normal']['ignored_scenario_option'] = True
    with pytest.raises(ValueError, match='Additional properties'): validate_asset('fixture', fixture)
    oracle = store.get('oracle', 'ORDER-001')
    oracle['graders'][0]['rubric'] = {'dimensions': {'correctness': 'Match truth'}, 'referencee': 'typo'}
    with pytest.raises(ValueError, match='Additional properties'): validate_asset('oracle', oracle)


def test_source_watch_actual_documents_validate_and_retry_is_idempotent(tmp_path):
    from test_agent_evaluation_operations import Sources
    from iatest.evaluation.sources import watch_sources
    store = EvaluationStore(tmp_path, 'demo'); initialize(store)
    result = watch_sources(tmp_path, 'demo', 'assets/agent/source-families/agent-families-v1.json', client_factory=Sources, operation_id='watch-fixed')
    validate_runtime('operation_result', result)
    for source in result['sources']: validate_runtime('source_monitor_ledger', source)
    class MustNotFetch:
        def __init__(self, *args): raise AssertionError('completed operation replayed')
    assert watch_sources(tmp_path, 'demo', 'assets/agent/source-families/agent-families-v1.json', client_factory=MustNotFetch, operation_id='watch-fixed') == result


def test_frozen_metric_specs_reject_registry_drift_before_invocation(tmp_path):
    from test_evaluation_delivery import reference_assets
    from iatest.evaluation.service import preflight
    store, _, _ = reference_assets(tmp_path)
    manifest = store.freeze('assets/agent/suites/answer.json')
    assert manifest['metric_specs']
    manifest['metric_specs'][0]['normalization_version'] = 'drift'
    with pytest.raises(ValueError, match='Frozen metric specifications'): preflight(manifest)


def test_generation_plan_cannot_change_quotas_or_read_holdout_content(tmp_path):
    import json
    from iatest.ai.provider import ModelResponse, TokenUsage
    from iatest.evaluation.generation import generate_dataset
    from test_agent_evaluation import assets
    store = assets(tmp_path, 'http://127.0.0.1:9999')
    dataset = store.get('dataset', 'orders'); dataset['version'] = 'with-held'
    held = copy.deepcopy(dataset['cases'][0]); held.update(id='HELD', family_id='held-family', partition='holdout')
    held['input']['messages'][0]['content'] = 'SECRET_HELD_OUT_CONTENT'
    dataset['cases'].append(held); store.import_asset('dataset', dataset)
    recipe = store.get('generation_recipe', 'order-generation-v1'); recipe.update(version='bad-plan', requested_cases=1, coverage_quotas={'normal': 1})
    store.import_asset('generation_recipe', recipe)
    class BadPlanner:
        def __init__(self, config): pass
        def complete(self, **kwargs):
            context = json.loads(kwargs['messages'][-1]['content'])
            assert 'SECRET_HELD_OUT_CONTENT' not in kwargs['messages'][-1]['content']
            row = {'category': 'normal', 'count': 2, 'family_id': context['development_cases'][0]['family_id'], 'language': 'zh-CN', 'difficulty': 'hard', 'rationale': 'Invalid extra allocation'}
            return ModelResponse(json.dumps({'plan': [row]}), usage=TokenUsage(total_tokens=100))
    with pytest.raises(ValueError):
        generate_dataset(tmp_path, 'demo', 'assets/agent/generation-recipes/order-generation-v1.json', activate=True, gateway_factory=BadPlanner)
    assert not store.list('dataset') or all(d['id'] != 'orders-generated' for d in store.list('dataset'))


def test_unverified_source_notification_wakes_watch_without_claiming_change(tmp_path):
    from iatest.evaluation.sources import notify_source, watch_sources
    from iatest.evaluation.refresh import tick
    from test_agent_evaluation_operations import Sources
    store = EvaluationStore(tmp_path, 'demo'); initialize(store)
    reference = 'assets/agent/source-families/agent-families-v1.json'
    registry = store.resolve(reference)[1]; family = registry['families'][0]
    url = family['discovery_entries'][0]
    policy = store.get('refresh_policy', 'agent-refresh-v1'); policy.update(version='hints', jobs=[policy['jobs'][0]])
    policy['jobs'][0]['bootstrap_on_first_use'] = False
    store.import_asset('refresh_policy', policy)
    stamp = datetime.now(UTC)
    calls = []
    def executor(root, project, job, operation):
        calls.append(operation)
        return watch_sources(root, project, job['resource_ref'], client_factory=Sources, operation_id=operation)
    tick(tmp_path, 'demo', 'assets/agent/refresh-policies/agent-refresh-v1.json', stamp=stamp, executor=executor)
    assert not calls
    hint = notify_source(tmp_path, 'demo', reference, family['id'], url, 'release-1')
    assert hint['verified_change'] is False and all(e['topic'] == 'source_hint' for e in store.ledger.events())
    assert notify_source(tmp_path, 'demo', reference, family['id'], url, 'release-1')['event_id'] == hint['event_id']
    tick(tmp_path, 'demo', 'assets/agent/refresh-policies/agent-refresh-v1.json', stamp=stamp+timedelta(seconds=1), executor=executor)
    assert len(calls) == 1
    assert all(e['topic'] != 'source_hint' for e in store.ledger.events())
    assert any(e['topic'] == 'source_change_verified' for e in store.ledger.events())
    with pytest.raises(ValueError, match='outside'):
        notify_source(tmp_path, 'demo', reference, family['id'], 'https://unregistered.invalid/source', 'release-2')


def test_typed_usage_metrics_preserve_self_reported_authority_and_missing_values():
    from iatest.evaluation.metrics import evaluate_metrics
    from iatest.evaluation.traces import normalize
    trace = normalize({'output': {'text': 'done', 'data': {}}}, run_id='run-1', trial_id='trial-1')
    profile = {'selected_metrics': [{'id': 'target_tokens'}, {'id': 'target_cost'}, {'id': 'judge_tokens'}]}
    row = {'metrics': {'target_tokens': {'value': 100, 'source': 'target_reported', 'estimated': True}, 'target_cost': None}}
    results = {m['metric_id']: m for m in evaluate_metrics(profile, {}, trace, {}, row)}
    assert results['target_tokens']['raw_value'] == 100 and results['target_tokens']['details']['measurement_authority'] == 'target_reported'
    assert results['target_cost']['raw_value'] is None and results['judge_tokens']['status'] == 'not_observed'


def test_html_evidence_escapes_agent_supplied_scripts():
    from iatest.evaluation.report_views import evidence_sections
    from iatest.evaluation.contracts import canonical
    html = evidence_sections('snapshot.json', canonical({'output': {'text': '<script>alert(1)</script>'}}))
    assert '<script>' not in html and '&lt;script&gt;' in html


@pytest.mark.parametrize('events,partial', [
    ([{'seq': 2, 'type': 'heartbeat', 'payload': {}}], True),
    ([{'seq': 1, 'type': 'heartbeat', 'payload': {}}, {'seq': 1, 'type': 'heartbeat', 'payload': {'changed': True}}], True),
    ([{'seq': 1, 'type': 'heartbeat', 'payload': {}, 'trial_id': 'other-trial'}], True),
    ([{'seq': 1, 'type': 'assistant.delta', 'payload': {'text': ''}}], False),
])
def test_event_gaps_conflicting_replays_and_cross_trial_pages_stay_partial(tmp_path, events, partial):
    from iatest.evaluation.adapters import AgentHTTP
    from iatest.evaluation.connections import enroll
    from iatest.execution.control import RunControl
    enroll(tmp_path, 'events', 'http://127.0.0.1:9999')
    target = {'adapter': 'http_standard', 'endpoint': {'base_url': 'http://127.0.0.1:9999'}, 'auth': {'connection_ref': 'events'}, 'capabilities': {'tool_events': True}}
    adapter = AgentHTTP(tmp_path, 'demo', target, RunControl())
    adapter.request = {'trial_id': 'trial-1', 'session_id': 'session-1'}
    adapter.snapshot = {'run_id': 'remote'}; adapter.current_request_id = 'request-1'; adapter.mark_invocation()
    adapter.http = lambda *args: {'status_code': 200, 'json': {'events': events, 'next_seq': max(e['seq'] for e in events), 'has_more': False}}
    try:
        adapter.collect_events()
        assert adapter.remote_trace_partial is partial
        assert adapter.first_text_ms is None
    finally: adapter.close()


def test_generation_rejects_insufficient_planning_budget_before_model_dispatch(tmp_path):
    from test_agent_evaluation import assets
    from iatest.evaluation.generation import generate_dataset
    store = assets(tmp_path, 'http://127.0.0.1:9999')
    recipe = store.get('generation_recipe', 'order-generation-v1'); recipe.update(version='two-calls', requested_cases=1, coverage_quotas={'normal': 1})
    recipe['budget']['max_model_calls'] = 2; store.import_asset('generation_recipe', recipe)
    class MustNotCall:
        def __init__(self, config): raise AssertionError('budget was not preflighted')
    with pytest.raises(ValueError, match='at least 3 model calls'):
        generate_dataset(tmp_path, 'demo', 'assets/agent/generation-recipes/order-generation-v1.json', gateway_factory=MustNotCall)


def test_fault_configuration_is_executed_and_keeps_single_business_effect(tmp_path):
    from examples.evaluation.reference_agent import ProtocolReferenceAgent
    from test_agent_evaluation import assets
    from iatest.evaluation.service import run_suite
    with ProtocolReferenceAgent() as agent:
        store = assets(tmp_path, agent.url)
        fixture = store.get('fixture', 'order-shop-v1'); fixture['version'] = 'custom-fault'
        fixture['scenarios']['lost_response_after_commit']['faults'][0]['id'] = 'custom-lost-response'
        store.import_asset('fixture', fixture)
        oracle = store.get('oracle', 'ORDER-002'); oracle['version'] = 'custom-fault'
        for grader in oracle['graders']:
            if grader.get('allowed_fault_ids'): grader['allowed_fault_ids'] = ['custom-lost-response']
        store.import_asset('oracle', oracle)
        result = run_suite(tmp_path, 'demo', 'assets/agent/suites/order-compare.json')
        assert result.verdict == 'passed'
        trials = list((store.run_directory(result.run_id)/'trials').glob('*/result.json'))
        assert all(read_json(path)['metrics']['side_effects'] == 1 for path in trials)
        traces = ''.join(path.read_text(encoding="utf-8") for path in (store.run_directory(result.run_id)/'trials').glob('*/trajectory.jsonl'))
        assert 'custom-lost-response' in traces


@pytest.mark.parametrize('suffix', ['/../other', '/%2e%2e/other', '/%252e%252e/other', '/%5c..%5cother'])
def test_primary_source_scope_rejects_encoded_path_escape(suffix):
    from iatest.evaluation.sources import publication_in_scope
    family = {'stable_identifiers': {'github_repo': 'publisher/benchmark'}, 'discovery_entries': ['https://github.com/publisher/benchmark'], 'version_entries': []}
    assert publication_in_scope('https://github.com/publisher/benchmark/releases/v1', [family])
    assert not publication_in_scope('https://github.com/publisher/benchmark'+suffix, [family])
