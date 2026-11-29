"""Cancellation keeps the current workspace and never accepts foreign redirects."""
from http.server import ThreadingHTTPServer
import threading
from urllib.parse import parse_qs, urlparse

import httpx
import pytest

from iatest.core.config import init_project
from iatest.web.i18n import set_current_locale
from iatest.web.security import ConsoleSecurity
from iatest.web.server import handle_action, make_handler
from iatest.web.task_store import create_task, list_tasks, update_task


@pytest.fixture
def workspace(tmp_path):
    init_project(tmp_path, 'demo')
    set_current_locale('zh')
    yield tmp_path
    set_current_locale('zh')


class Handler:
    def redirect(self, location):
        self.location = location


def cancel(root, task_id, return_to='', project='demo'):
    handler = Handler()
    handle_action(root, project, '/actions/cancel-task', {
        'task_id': [task_id], 'return_to': [return_to],
    }, handler)
    return urlparse(handler.location)


@pytest.mark.parametrize('path,query', [
    ('/evaluation', 'view=assets&mode=import&lang=zh'),
    ('/evaluation', 'view=setup&mode=workload&asset=load-v1'),
    ('/evaluation', 'view=updates&mode=policies&job=weekly'),
    ('/evaluation', 'view=runs&run=eval-test'),
    ('/testing', 'tab=runs'), ('/mobile', 'tab=devices'),
    ('/assets', 'view=plans&q=demo'), ('/cases', ''),
])
def test_cancelling_keeps_the_page_and_selected_view(workspace, path, query):
    task = create_task(workspace, 'demo', 'eval-bootstrap', '评测标准首次研究', resumable=False)
    result = cancel(workspace, task['id'], path + '?' + query)
    assert result.path == path
    params = parse_qs(result.query)
    assert {k: v for k, v in params.items() if k not in {'project', 'message'}} == parse_qs(query)
    assert params['project'] == ['demo'] and params['message'] == ['已请求取消任务']
    record = next(t for t in list_tasks(workspace, 'demo') if t['id'] == task['id'])
    assert record['cancel_requested'] and record['status'] == 'cancelled'


@pytest.mark.parametrize('action,path', [
    ('eval-bootstrap', '/evaluation'), ('eval-run', '/evaluation'),
    ('mobile-run', '/mobile'), ('testing-run', '/testing'),
    ('discover', '/interfaces'), ('generate', '/cases'), ('run', '/cases'),
])
def test_old_forms_without_return_context_fall_back_to_the_task_workspace(workspace, action, path):
    task = create_task(workspace, 'demo', action, action, resumable=False)
    assert cancel(workspace, task['id']).path == path


@pytest.mark.parametrize('return_to', [
    'https://evil.example/evaluation', '//evil.example/evaluation',
    '/actions/delete-case', '/session?token=x', '/static/app.js',
    '/evaluation\r\nLocation: https://evil.example', '/evaluation?' + 'x=1&' * 70,
])
def test_cancellation_rejects_non_page_and_foreign_return_locations(workspace, return_to):
    task = create_task(workspace, 'demo', 'eval-bootstrap', 'study', resumable=False)
    result = cancel(workspace, task['id'], return_to)
    assert not result.scheme and not result.netloc and result.path == '/evaluation'
    assert parse_qs(result.query)['project'] == ['demo']


def test_cancellation_preserves_project_and_replaces_stale_feedback(workspace):
    task = create_task(workspace, 'demo', 'eval-bootstrap', 'study', resumable=False)
    result = cancel(workspace, task['id'], '/evaluation?project=other&view=assets&message=old&_csrf=secret&token=secret')
    assert parse_qs(result.query) == {'project': ['demo'], 'view': ['assets'], 'message': ['已请求取消任务']}


@pytest.mark.parametrize('status', ['completed', 'failed', 'cancelled'])
def test_finished_tasks_do_not_claim_a_new_cancellation_was_requested(workspace, status):
    task = create_task(workspace, 'demo', 'eval-bootstrap', 'study', resumable=False)
    update_task(workspace, 'demo', task['id'], status=status)
    result = cancel(workspace, task['id'], '/evaluation?view=assets&mode=import')
    assert parse_qs(result.query)['message'] == ['任务已结束或不存在，无需取消']
    record = next(t for t in list_tasks(workspace, 'demo') if t['id'] == task['id'])
    assert record['status'] == status and not record['cancel_requested']


def test_foreign_project_task_is_not_cancelled(workspace):
    task = create_task(workspace, 'other', 'eval-bootstrap', 'study', resumable=False)
    result = cancel(workspace, task['id'], '/evaluation?project=other&view=assets')
    assert parse_qs(result.query)['project'] == ['demo']
    assert parse_qs(result.query)['message'] == ['任务已结束或不存在，无需取消']
    record = list_tasks(workspace, 'other')[0]
    assert record['status'] == 'queued' and not record['cancel_requested']


def test_cancellation_post_preserves_authentication_csrf_and_running_state(workspace):
    task = create_task(workspace, 'demo', 'eval-bootstrap', 'study', resumable=False)
    update_task(workspace, 'demo', task['id'], status='running')
    security = ConsoleSecurity(require_session=True)
    server = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(workspace, 'demo', security=security))
    security.port = server.server_port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = 'http://127.0.0.1:' + str(server.server_port)
    data = {'project':'demo', 'task_id':task['id'], '_csrf':security.csrf,
            'return_to':'/evaluation?project=demo&view=assets&mode=import'}
    try:
        with httpx.Client(base_url=origin, trust_env=False) as client:
            assert client.post('/actions/cancel-task', data=data).status_code == 401
            client.cookies.set('iatest_session', security.session)
            assert client.post('/actions/cancel-task', data={**data, '_csrf':'wrong'}, headers={'Origin':origin}).status_code == 403
            assert client.post('/actions/cancel-task', data=data, headers={'Origin':'https://evil.example'}).status_code == 403
            response = client.post('/actions/cancel-task', data=data, headers={'Origin':origin})
            assert response.status_code == 303
            target = urlparse(response.headers['location'])
            assert target.path == '/evaluation' and parse_qs(target.query)['mode'] == ['import']
            record = next(t for t in list_tasks(workspace, 'demo') if t['id'] == task['id'])
            assert record['cancel_requested'] and record['status'] == 'running'
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)
