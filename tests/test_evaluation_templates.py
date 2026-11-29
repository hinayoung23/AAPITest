"""Downloaded examples must survive the real import and HTTP boundaries."""
from http.server import ThreadingHTTPServer
import json
import threading
from urllib.parse import urlparse

import httpx
import pytest

from iatest.core.config import init_project
from iatest.evaluation.contracts import GROUPS
from iatest.evaluation.importing import commit, preview
from iatest.evaluation.storage import EvaluationStore
from iatest.evaluation.templates import template_download
from iatest.web.evaluation import render_evaluation
from iatest.web.i18n import set_current_locale
from iatest.web.security import ConsoleSecurity
from iatest.web.server import make_handler


@pytest.fixture
def workspace(tmp_path):
    init_project(tmp_path, 'demo')
    set_current_locale('zh')
    yield tmp_path, EvaluationStore(tmp_path, 'demo')
    set_current_locale('zh')


@pytest.mark.parametrize('kind', GROUPS)
def test_asset_template_can_be_imported_without_initialization(workspace, kind):
    _, store = workspace
    content, mime, filename = template_download(kind)
    assert mime.startswith('application/json') and filename.endswith('.json')
    asset = json.loads(content)
    store.import_asset(kind, asset)
    assert store.get(kind, asset['id']) == asset


@pytest.mark.parametrize('variant', ['http_standard', 'http_mapping', 'stdio'])
def test_external_target_templates_select_the_intended_adapter(workspace, variant):
    _, store = workspace
    content, _, _ = template_download('target', variant)
    asset = json.loads(content)
    assert asset['adapter'] == variant
    store.import_asset('target', asset)
    assert len(store.list('target')) == 1


@pytest.mark.parametrize('variant', ['single_turn', 'multi_turn'])
def test_csv_template_previews_and_commits_in_a_fresh_project(workspace, variant):
    root, store = workspace
    data, mime, filename = template_download('table', variant)
    assert data.startswith(b'\xef\xbb\xbf') and mime.startswith('text/csv')
    result = preview(root, 'demo', data, filename, 'example-import', '1')
    assert not result['errors']
    assert result['valid_cases'] == (1 if variant == 'multi_turn' else 2)
    assert 'expected_text' not in json.dumps(result, ensure_ascii=False)
    commit(root, 'demo', result['id'])
    cases = store.get('dataset', 'example-import')['cases']
    for case in cases:
        oracle = store.resolve(case['oracle_ref'])[1]
        assert oracle['case_id'] == case['id']
        if variant == 'multi_turn':
            assert oracle['graders'][0]['type'] == 'conversation_constraints'
            driver = store.resolve(case['user_driver_ref'])[1]
            assert driver['steps'][0]['message']['content'].startswith('刚才的代号')
        else:
            assert oracle['graders'][0]['assertions'][0]['op'] == 'eq'


def test_import_views_expose_downloads_and_filling_guidance(workspace):
    root, _ = workspace
    asset = render_evaluation(root, 'demo', urlparse('/evaluation?view=assets&mode=import'))
    table = render_evaluation(root, 'demo', urlparse('/evaluation?view=assets&mode=table-import'))
    assert 'data-eval-asset-template' in asset and 'HTTP 映射模板' in asset and '本地进程模板' in asset
    assert '下载单轮 CSV 模板' in table and '下载多轮 CSV 模板' in table
    assert '精确匹配' in table
    for content in (asset, table):
        main = content.split('<main ', 1)[1].split('</main>', 1)[0]
        assert '<pre' not in main and '<textarea name="content"' not in main


def test_template_http_downloads_keep_authentication_and_never_read_project_assets(workspace):
    root, store = workspace
    security = ConsoleSecurity(require_session=True)
    server = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(root, 'demo', security=security))
    security.port = server.server_port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = 'http://127.0.0.1:' + str(server.server_port)
    try:
        with httpx.Client(base_url=url, trust_env=False) as client:
            path = '/evaluation-template?project=demo&kind=target'
            assert client.get(path).status_code == 401
            assert client.head(path).status_code == 401
            client.cookies.set('iatest_session', security.session)
            content, mime, filename = template_download('target')
            for method in ('GET', 'HEAD'):
                response = client.request(method, path)
                assert response.status_code == 200
                assert response.headers['content-type'] == mime
                assert response.headers['content-disposition'] == 'attachment; filename="' + filename + '"'
                assert int(response.headers['content-length']) == len(content)
                assert response.headers['cache-control'] == 'no-store'
                assert response.headers['x-content-type-options'] == 'nosniff'
                assert response.content == (content if method == 'GET' else b'')
            # Replacing a saved target cannot change the public template bytes.
            private = json.loads(content)
            private['version'] = 'PRIVATE_PROJECT_CONFIGURATION_CANARY'
            store.import_asset('target', private)
            assert client.get(path).content == content
            for query in ('kind=../../.env', 'kind=plan', 'kind=table&variant=unknown',
                          'kind=target&variant=../../.env', 'kind=suite&variant=stdio', ''):
                assert client.get('/evaluation-template?' + query).status_code == 400
            csv = client.get('/evaluation-template?kind=table&variant=multi_turn')
            assert csv.status_code == 200
            assert csv.content == template_download('table', 'multi_turn')[0]
            assert not store.list('dataset') and not store.ledger.list('ai_usage')
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)
