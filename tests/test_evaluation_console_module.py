"""External evaluation has its own console area and inventories."""

from html.parser import HTMLParser
from urllib.parse import urlencode, urlparse

import pytest

from iatest.core.config import init_project
from iatest.engines.contracts import EngineResult
from iatest.evaluation.cli import initialize
from iatest.evaluation.contracts import GROUPS
from iatest.evaluation.storage import EvaluationStore
from iatest.web.i18n import set_current_locale
from iatest.web.server import route_get


@pytest.fixture
def module(tmp_path):
    init_project(tmp_path, "demo")
    set_current_locale("zh")
    store = EvaluationStore(tmp_path, "demo")
    initialize(store)
    suite = store.list("suite")[0]
    store.engine.save_plan({
        "id": "external-agent-plan", "kind": "agent",
        "spec": {"suite_ref": "assets/agent/suites/" + suite["id"] + ".json"},
    })
    store.engine.save_plan({
        "id": "regular-web-plan", "kind": "web", "spec": {
            "start_url": "https://test.example", "allowed_origins": ["https://test.example"],
            "steps": [{"op": "expect", "target": {"id": "status"}, "assert": "exists"}],
        },
    })
    yield tmp_path, store
    set_current_locale("zh")


def main(content):
    return content.split('<main ', 1)[1].split('</main>', 1)[0]


@pytest.mark.parametrize("locale,title", [
    ("zh", "Agent 评测"), ("en", "Agent evaluation"), ("ja", "Agent評価"),
    ("fr", "Évaluation des agents"), ("ru", "Оценка агентов"),
])
def test_evaluation_is_primary_module_with_its_own_sections(module, locale, title):
    root, store = module
    set_current_locale(locale)
    content = route_get(root, "demo", urlparse("/evaluation?project=demo"))
    nav = content.split('class="site-nav"', 1)[1].split('</nav>', 1)[0]
    class Navigation(HTMLParser):
        def handle_starttag(self, tag, attrs):
            if tag == 'a' and dict(attrs).get('aria-current') == 'page':
                self.current = dict(attrs)['href']
    navigation = Navigation()
    navigation.feed('<nav' + nav)
    assert navigation.current == '/evaluation?project=demo'
    assert f'href="/evaluation?project=demo">{title}</a>' in nav
    assert f'<h1>{title}</h1>' in content
    body = main(content)
    assert 'data-module="agent-evaluation"' in body
    assert 'data-eval-view="overview"' in body
    for section in ("overview", "setup", "assets", "runs", "updates"):
        assert 'view=' + section in body
    assert '/actions/eval-configure-run' not in body
    assert '<pre' not in body and '<textarea' not in body
    assets = main(route_get(root, 'demo', urlparse('/evaluation?view=assets')))
    for kind in GROUPS:
        assert 'kind=' + kind in assets
    dataset = main(route_get(root, 'demo', urlparse('/evaluation?view=assets&kind=dataset')))
    assert store.list("dataset")[0]["id"] in dataset
    setup = main(route_get(root, 'demo', urlparse('/evaluation?view=setup')))
    assert '/actions/eval-configure-run?project=demo' in setup
    assert '/actions/testing-build' not in setup
    plans = main(route_get(root, 'demo', urlparse('/evaluation?view=assets&kind=plan')))
    assert 'external-agent-plan' in plans


def test_general_test_catalog_and_assets_exclude_agent_data(module):
    root, store = module
    for path in ("/testing", "/testing?group=services", "/testing?tab=api"):
        body = main(route_get(root, "demo", urlparse(path)))
        assert "/evaluation" not in body
        assert "tab=agent" not in body
    for path in ("/assets", "/assets?view=plans", "/assets?category=ui"):
        body = main(route_get(root, "demo", urlparse(path)))
        assert "regular-web-plan" in body
        assert "external-agent-plan" not in body
        assert 'data-asset-key="artifact-agent_' not in body
    # The backend inventory and execution contract remain available to the module.
    assert store.engine.get_plan("external-agent-plan")["kind"] == "agent"


def test_old_agent_links_enter_the_independent_area(module):
    root, store = module
    target = store.list("target")[0]["id"]
    for path in (
        "/testing?tab=agent", "/assets?category=agent",
        "/assets?" + urlencode({"asset": "artifact-agent_target:" + target}),
    ):
        content = route_get(root, "demo", urlparse(path))
        assert 'aria-current=page href="/evaluation?project=demo"' in content
        assert 'data-module="agent-evaluation"' in content
        assert 'view=assets' in main(content)


def test_filtering_agent_results_precedes_the_recent_result_limit(module):
    root, store = module
    with store.engine.connection():
        store.engine.save_result(EngineResult(
            "regular-web-plan", "web", run_id="web-saved-result", verdict="passed",
        ))
        for index in range(55):
            store.engine.save_result(EngineResult(
                "external-agent-plan", "agent", run_id="eval-agent-" + str(index), verdict="passed",
            ))
    assert all(row["kind"] == "agent" for row in store.engine.runs())
    assert len(store.engine.runs(2, kind="agent")) == 2
    assert store.engine.runs(kind="web")[0]["run_id"] == "web-saved-result"
    assert [row["run_id"] for row in store.engine.runs(exclude_kinds=("agent",))] == ["web-saved-result"]
    body = main(route_get(root, "demo", urlparse("/testing?tab=runs")))
    assert 'data-run-id="web-saved-result"' in body
    assert 'data-run-id="eval-agent-' not in body
    results = main(route_get(root, "demo", urlparse("/results")))
    assert '<strong class="result-count">1</strong>' in results
    store.ledger.put("runs", "eval-agent-0", {
        "run_id": "eval-agent-0", "verdict": "passed", "lifecycle": "completed",
    })
    assert "eval-agent-0" in main(route_get(root, "demo", urlparse("/evaluation")))


def test_agent_failure_without_task_report_remains_visible_in_its_module(module):
    root, store = module
    store.engine.save_result(EngineResult(
        'external-agent-plan', 'agent', run_id='eval-configuration-failed',
        lifecycle='environment_error', verdict='inconclusive', error='Target configuration unavailable <test>',
    ))
    assert not store.ledger.get('runs', 'eval-configuration-failed', {})
    body = main(route_get(root, 'demo', urlparse('/evaluation')))
    assert 'data-agent-run-id="eval-configuration-failed"' in body
    assert 'Target configuration unavailable &lt;test&gt;' in body
    assert 'eval-configuration-failed' not in main(route_get(root, 'demo', urlparse('/testing?tab=runs')))


def test_general_capability_view_excludes_agent_engine(module):
    from iatest.engines.registry import create_engine_registry

    root, _ = module
    body = main(route_get(root, "demo", urlparse("/testing?tab=capabilities")))
    assert '<h2>agent</h2>' not in body
    assert '"kind": "agent"' not in body
    assert "agent" in create_engine_registry(root, "demo").capabilities()
