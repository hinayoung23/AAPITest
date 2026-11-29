"""Focused pages, structured payloads and the authenticated form boundary."""
import copy
from http.server import ThreadingHTTPServer
import json
import threading
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from iatest.core.config import init_project
from iatest.core.schema import schema_errors
from iatest.evaluation.cli import initialize
from iatest.evaluation.contracts import RUBRIC, digest
from iatest.evaluation.display import render_value
from iatest.evaluation.report_views import report_sections, public_report
from iatest.evaluation.semantic import validate_quotes
from iatest.evaluation.storage import EvaluationStore, write_json
from iatest.web.evaluation import handle_evaluation_action, render_evaluation
from iatest.web.evaluation_editors import prepare_form
from iatest.web.evaluation_settings import configure_workload
from iatest.web.i18n import set_current_locale
from iatest.web.security import ConsoleSecurity
from iatest.web.server import make_handler


@pytest.fixture
def workspace(tmp_path):
    init_project(tmp_path, 'demo')
    set_current_locale('zh')
    store = EvaluationStore(tmp_path, 'demo')
    initialize(store)
    yield tmp_path, store
    set_current_locale('zh')


def fields(**values):
    return {key: value if isinstance(value, list) else [str(value)] for key, value in values.items()}


@pytest.mark.parametrize('query', [
    '', 'view=setup', 'view=setup&mode=prepare', 'view=setup&mode=workload',
    'view=assets', 'view=assets&kind=dataset', 'view=assets&kind=oracle',
    'view=assets&mode=import', 'view=assets&mode=table-import', 'view=assets&mode=domain',
    'view=runs', 'view=runs&mode=compare', 'view=runs&mode=history',
    'view=runs&mode=history&history_action=receipt', 'view=runs&mode=history&history_action=diagnose',
    'view=updates', 'view=updates&mode=policies', 'view=updates&mode=candidates',
    'view=updates&mode=calibration', 'view=updates&mode=operations',
])
def test_views_have_readable_content_without_source_editors(workspace, query):
    root, _ = workspace
    html = render_evaluation(root, 'demo', urlparse('/evaluation?' + query))
    main = html.split('<main ', 1)[1].split('</main>', 1)[0]
    assert '<pre' not in main
    assert all('textarea name="' + name + '"' not in main for name in ('content', 'rubric', 'assessment', 'phases', 'mapping', 'defaults'))
    assert 'data-eval-view=' in main
    if not query:
        assert '<form' not in main and '准备目标与数据' in main
    elif query == 'view=setup':
        assert '完整任务并发' in main and '先使用诊断模式' in main
        assert 'eval-three' in main


def test_asset_details_are_rendered_and_private_oracle_truth_is_not_dumped(workspace):
    root, store = workspace
    asset = store.list('suite')[0]
    html = render_evaluation(root, 'demo', urlparse('/evaluation?view=assets&kind=suite&asset=' + asset['id']))
    assert '评测套件' in html and 'dataset_ref' not in html
    assert 'schema_version' not in html and '&quot;schema_version&quot;' not in html
    assert '<dl class="eval-key-values">' in html
    assert '/actions/eval-run' in html and '保留套件内的全部目标' in html
    importing = render_evaluation(root, 'demo', urlparse('/evaluation?view=assets&mode=import'))
    assert '/actions/eval-init' in importing
    rendered = render_value({'a': ['<script>evil</script>', {'b': 3}]})
    assert '&lt;script&gt;evil&lt;/script&gt;' in rendered and '<script>' not in rendered
    assert '<dl' in rendered and '<ul' in rendered
    status_and_text = render_value({'text': 'passed', 'status': 'passed'})
    assert '<dd>passed</dd>' in status_and_text and '<dd>通过</dd>' in status_and_text
    assert 'CANARY' not in render_value(public_report({'expected': 'CANARY', 'metrics': {'actual': 'CANARY', 'count': 2}}))


def test_structured_rubric_builds_the_existing_validated_contract(workspace):
    _, store = workspace
    source = fields(rubric_enabled='true', rubric_dimensions=['correctness', 'clarity'],
                    rubric_correctness='与参考一致', rubric_clarity='表达清楚', rubric_backend='builtin',
                    rubric_reference='可信参考', rubric_document='文档内容')
    original = copy.deepcopy(source)
    prepared = prepare_form(store, 'calibrate', source)
    rubric = json.loads(prepared['rubric'][0])
    assert schema_errors(rubric, RUBRIC) == []
    assert rubric['dimensions'] == {'correctness': '与参考一致', 'clarity': '表达清楚'}
    assert rubric['documents'][0]['text'] == '文档内容'
    assert source == original
    source['rubric_dimensions'] = ['invented']
    with pytest.raises(ValueError, match='维度'):
        prepare_form(store, 'calibrate', source)


def test_structured_table_mapping_has_no_json_authored_by_the_user(workspace):
    root, store = workspace
    form = prepare_form(store, 'table-preview', fields(
        structured=1, column_case_id='编号', column_input_text='问题', column_expected_text='答案',
        default_profile_ref='assets/agent/profiles/workflow-tool-v1.json', ignore_columns='备注',
    ))
    assert json.loads(form['mapping'][0]) == {'columns': {'编号': 'case_id', '问题': 'input_text', '答案': 'expected_text'}, 'ignore_columns': ['备注']}
    assert json.loads(form['defaults'][0])['profile_ref'].endswith('workflow-tool-v1.json')
    with pytest.raises(ValueError, match='同一源列'):
        prepare_form(store, 'table-preview', fields(structured=1, column_case_id='same', column_input_text='same'))


def test_structured_phases_apply_to_versioned_workload_without_starting(workspace):
    _, store = workspace
    prepared = prepare_form(store, 'configure-workload', fields(
        reference='assets/agent/workloads/order-soak-v1.json', mode='closed_loop', phase_index=['0', '2'],
        phase_0_id='warm', phase_0_seconds=1, phase_0_load=1, phase_0_measurement='false',
        phase_2_id='steady', phase_2_seconds=2, phase_2_load=2, phase_2_measurement='true',
    ))
    spec = configure_workload(store, lambda name: prepared.get(name, [''])[0])
    assert [phase['id'] for phase in spec['phases']] == ['warm', 'steady']
    assert spec['phases'][1]['users'] == 2
    assert not store.ledger.list('workloads')
    with pytest.raises(ValueError, match='阶段'):
        prepare_form(store, 'configure-workload', fields(phase_index=['0', '0']))


def test_human_review_binds_quotes_and_scores_to_frozen_task_view(workspace):
    _, store = workspace
    run_id, trial_id = 'eval-reviewed', 'trial-reviewed'
    operation = store.operation('judge', {'run_id': run_id, 'trial_id': trial_id})
    view = {'candidate_response': '退款期限为七天。', 'reference': '退款期限为七天。', 'documents': [], 'user_task': '退款规则？', 'conversation': []}
    frozen = {'view_id': 'view-reviewed', 'view_sha256': digest(view), 'view': view, 'rubric': {'dimensions': {'correctness': '符合参考'}}}
    write_json(store.run_directory(operation, operation=True) / 'judge-view.json', frozen)
    source = fields(structured=1, run_id=run_id, trial_id=trial_id, judge_operation_id=operation,
                    review_score_0=4, review_quote_0='退款期限为七天', reason='有原文依据', uncertainty='low')
    prepared = prepare_form(store, 'review', source)
    answer = json.loads(prepared['assessment'][0])
    validate_quotes(answer, frozen['view_id'], view, frozen['rubric']['dimensions'])
    assert answer['scores'] == {'correctness': 4}
    assert answer['evidence_refs'][0]['view_sha256'] == digest(view)
    with pytest.raises(ValueError, match='不一致'):
        prepare_form(store, 'review', {**source, 'run_id': ['eval-other']})
    with pytest.raises(ValueError, match='原文'):
        prepare_form(store, 'review', {**source, 'review_quote_0': ['捏造引文']})
    from iatest.web.evaluation_views import Workspace
    from iatest.web.evaluation_editors import review_form
    frozen['view']['reference'] = 'PRIVATE_REVIEW_CANARY'
    write_json(store.run_directory(operation, operation=True) / 'judge-view.json', frozen)
    public = review_form(Workspace(store.root, 'demo', urlparse('/evaluation?view=runs&run=' + run_id)), run_id)
    assert 'PRIVATE_REVIEW_CANARY' not in public and '退款期限为七天' not in public
    consent = review_form(Workspace(store.root, 'demo', urlparse('/evaluation?view=runs&run=' + run_id + '&review_op=' + operation)), run_id)
    assert '打开受限评分视图' in consent and 'PRIVATE_REVIEW_CANARY' not in consent


def test_existing_rubric_files_and_empty_answer_review_remain_supported(workspace):
    _, store = workspace
    rubric = {'dimensions': {'answer_relevance': 'Match task'}, 'documents': [{'id': 'a', 'text': 'one'}, {'id': 'b', 'text': 'two'}]}
    form = prepare_form(store, 'calibrate', fields(rubric_enabled='true', rubric=json.dumps(rubric)))
    assert json.loads(form['rubric'][0]) == rubric
    view = {'candidate_response': '', 'user_task': 'What is the policy?', 'reference': '', 'documents': [], 'conversation': []}
    operation = store.operation('judge', {'run_id': 'eval-empty', 'trial_id': 'trial-empty'})
    write_json(store.run_directory(operation, operation=True) / 'judge-view.json', {'view_id': 'view-empty', 'view': view, 'rubric': rubric})
    answer = json.loads(prepare_form(store, 'review', fields(
        structured=1, run_id='eval-empty', trial_id='trial-empty', judge_operation_id=operation,
        review_score_0=0, review_quote_0='What is the policy?', uncertainty='low', reason='No answer',
    ))['assessment'][0])
    validate_quotes(answer, 'view-empty', view, rubric['dimensions'])


def test_report_pagination_keeps_full_cohort_summary_and_no_raw_json():
    report = {'gate_verdict': 'failed', 'trials': [{'trial_id': 'trial-' + str(i), 'quality_verdict': 'passed' if i<20 else 'failed'} for i in range(25)]}
    html = report_sections(report, trial_page=2, page_url=lambda p: '/evaluation?page=' + str(p))
    assert '25 / 25' in html and '质量通过</dt><dd>20' in html
    assert '<summary>trial-0 ·' not in html and '<summary>trial-24 ·' in html
    assert '<pre' not in html and '案例分页' in html


@pytest.mark.parametrize('value', [0.0000123, 0.9999999, 1234567890.12345])
def test_numeric_display_preserves_small_costs_and_precise_thresholds(value):
    assert float(render_value(value)) == value


def test_form_error_redirect_preserves_active_editor(workspace):
    root, _ = workspace
    class Handler:
        def redirect(self, url):
            self.location = url
    handler = Handler()
    handle_evaluation_action(root, 'demo', '/actions/eval-import', fields(
        view='assets', _return_mode='import', asset_kind='target', content='{}',
    ), handler)
    query = parse_qs(urlparse(handler.location).query)
    assert query['view'] == ['assets'] and query['mode'] == ['import']
    assert query.get('message')


def test_console_preserves_form_origin_while_rejecting_forged_posts(workspace):
    root, _ = workspace
    security = ConsoleSecurity(require_session=True)
    server = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(root, 'demo', security=security))
    security.port = server.server_port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = 'http://127.0.0.1:' + str(server.server_port)
    try:
        with httpx.Client(base_url=origin, trust_env=False) as client:
            client.cookies.set('iatest_session', security.session)
            page = client.get('/evaluation?project=demo&view=assets&mode=import')
            assert page.status_code == 200 and page.headers['referrer-policy'] == 'strict-origin'
            data = {'project':'demo','_csrf':security.csrf,'asset_kind':'target','content':'{}','view':'assets'}
            response = client.post('/actions/eval-import', data=data, headers={'Origin':origin,'Sec-Fetch-Site':'same-origin'})
            assert response.status_code == 303
            assert client.post('/actions/eval-import', data=data, headers={'Origin':'https://foreign.example'}).status_code == 403
            assert client.post('/actions/eval-import', data=data, headers={'Origin':'null'}).status_code == 403
            assert client.post('/actions/eval-import', data={**data,'_csrf':'wrong'}, headers={'Origin':origin}).status_code == 403
    finally:
        server.shutdown(); server.server_close(); thread.join(2)
