"""Popup metadata is not proof that its initial document has navigated."""
from types import SimpleNamespace

import pytest

from iatest.core.sandbox import SandboxViolation, origin
from iatest.engines.web_contexts import BrowserContexts
from iatest.execution.control import RunCancelled


URL = "http://127.0.0.1:8766/popup"


def popup_browser(monkeypatch, frame_urls, actual_urls=None, *, cancel=False):
    browser = BrowserContexts()
    clock, selected, checked = [0.0], [], []
    frames, actual = iter(frame_urls), iter(actual_urls or [URL])

    def wait(seconds):
        if cancel:
            raise RunCancelled("cancelled")
        clock[0] += seconds

    def check_url(url):
        if origin(url) != origin(URL):
            raise SandboxViolation("outside plan")
        checked.append(url)

    def call(method, params=None):
        if method == "Target.getTargets":
            return {"targetInfos": [{"targetId": "popup", "browserContextId": "owned", "openerId": "main", "url": URL}]}
        assert method == "Target.attachToTarget"
        return {"sessionId": "popup-session"}

    def session_call(session, method):
        assert session == "popup-session"
        if method == "Page.enable":
            return {}
        assert method == "Page.getFrameTree"
        return {"frameTree": {"frame": {"id": "popup", "url": next(frames, "about:blank")}}}

    browser.pages = {"main": {"target": "main", "session": "main-session"}}
    browser.page_alias, browser.browser_context = "main", "owned"
    browser.cdp = SimpleNamespace(call=call)
    browser.scope = SimpleNamespace(check_browser=check_url)
    browser.control = SimpleNamespace(check=lambda: None, remaining=lambda: 1, wait=wait)
    browser._session_call = session_call
    browser.select_context = lambda target: selected.append(target)
    browser.evaluate = lambda expression: next(actual)
    monkeypatch.setattr("iatest.engines.web_contexts.time.monotonic", lambda: clock[0])
    return browser, selected, checked


def test_popup_waits_for_committed_document_after_metadata_match(monkeypatch):
    browser, selected, checked = popup_browser(monkeypatch, ["", "about:blank", URL])
    assert browser.page_action({"op": "expect_popup", "page": "popup", "url": URL})["url"] == URL
    assert selected == [{"page": "popup"}]
    assert checked == [URL, URL, URL]


def test_popup_checks_actual_location_after_document_changes(monkeypatch):
    browser, selected, _ = popup_browser(monkeypatch, [URL, URL], ["about:blank", URL])
    browser.page_action({"op": "expect_popup", "page": "popup", "url": URL})
    assert len(selected) == 2


def test_empty_popup_obeys_deadline_without_observing_dom(monkeypatch):
    browser, selected, _ = popup_browser(monkeypatch, [])
    with pytest.raises(ValueError, match="within the page budget"):
        browser.page_action({"op": "expect_popup", "page": "popup", "url": URL, "timeout_seconds": .1})
    assert selected == []


@pytest.mark.parametrize("actual", ["http://unapproved.invalid/", URL + "/changed"])
def test_popup_rejects_unapproved_or_changed_actual_url(monkeypatch, actual):
    browser, _, _ = popup_browser(monkeypatch, [URL], [actual])
    with pytest.raises((SandboxViolation, ValueError)):
        browser.page_action({"op": "expect_popup", "page": "popup", "url": URL})


def test_popup_rejects_unapproved_frame_before_observing_dom(monkeypatch):
    browser, selected, _ = popup_browser(monkeypatch, ["http://unapproved.invalid/"])
    with pytest.raises(SandboxViolation):
        browser.page_action({"op": "expect_popup", "page": "popup", "url": URL})
    assert selected == []


def test_popup_wait_is_cancellable(monkeypatch):
    browser, selected, _ = popup_browser(monkeypatch, [], cancel=True)
    with pytest.raises(RunCancelled):
        browser.page_action({"op": "expect_popup", "page": "popup", "url": URL})
    assert selected == []


def test_webdriver_popup_waits_before_validating_initial_document():
    from iatest.engines.webdriver import WebDriverSession

    browser = object.__new__(WebDriverSession)
    browser.pages, browser.page_alias = {"main": "main-handle"}, "main"
    locations = iter(["about:blank", "", URL])
    checked, commands = [], []
    browser.scope = SimpleNamespace(check_browser=lambda url: (origin(url), checked.append(url)))
    browser.control = SimpleNamespace(wait=lambda seconds: None)

    def command(method, path, data=None):
        commands.append((method, path))
        if path == "/window/handles":
            return ["main-handle", "popup-handle"]
        if path == "/url":
            return next(locations)
        assert path == "/window" and data == {"handle": "popup-handle"}

    browser.command = command
    assert browser.page_action({"op": "expect_popup", "page": "popup", "url": URL}) == {"page": "popup"}
    assert browser.pages["popup"] == "popup-handle" and browser.page_alias == "popup"
    assert checked == [URL]
    assert commands.count(("GET", "/url")) == 3
