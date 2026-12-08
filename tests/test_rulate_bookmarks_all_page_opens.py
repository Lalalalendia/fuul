"""Book-page bookmark collection is a common, non-blocking side effect."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from full_cycle_app.common.performance import profiled_page_goto
from full_cycle_app.rulate.book_snapshot import (
    collect_rulate_book_page_snapshot,
    extract_rulate_bookmark_count_from_html,
)
from full_cycle_app.rulate.bookmark_monitor import (
    main_rulate_book_id,
    record_bookmark_from_html,
    record_bookmark_from_page,
    register_bookmark_store,
    unregister_bookmark_store,
)
from full_cycle_app.rulate.project_resolver import parse_rulate_project_html
from full_cycle_app.storage.store import ProjectStore


BOOK_URL = "https://tl.rulate.ru/book/777001"


def book_html(count="6 чел. (в избранном - 0)", *, external_table=False):
    detail = f'<dl class="info"><dt>В закладках:</dt><dd>{count}</dd></dl>'
    return (
        '<html><main><h1>Название книги</h1>'
        '<aside class="ads"><dl class="info"><dt>В закладках:</dt><dd>999 чел.</dd></dl></aside>'
        + ('<div id="Info"></div>' + detail if external_table else '<div id="Info">' + detail + '</div>')
        + '</main></html>'
    )


class FakePage:
    def __init__(self, html, initial_url="about:blank", raw_value=None):
        self.url = initial_url
        self.html = html
        self.raw_value = raw_value
        self.goto_calls = []
        self.eval_calls = 0
        self.content_calls = 0

    def goto(self, url, *args, **kwargs):
        self.url = url
        self.goto_calls.append(url)
        return SimpleNamespace(status=200)

    def evaluate(self, js):
        self.eval_calls += 1
        return self.raw_value

    def content(self):
        self.content_calls += 1
        return self.html


@pytest.fixture
def store(tmp_path):
    db = ProjectStore(tmp_path / "projects.sqlite3")
    aid = db.add_account(login="all opens", site_user_id=7023)
    project_id = db.add_project(
        account_id=aid, rulate_book_id=777001, rulate_url=BOOK_URL,
        title_ru="Название книги",
    )
    register_bookmark_store(db)
    yield db, aid, project_id
    unregister_bookmark_store(db)
    db.close()


def current_count(db, project_id):
    return db.get_project(project_id)["rulate_bookmark_count"]


@pytest.mark.parametrize("url,book_id", [
    (BOOK_URL, 777001),
    (BOOK_URL + "/", 777001),
    (BOOK_URL + "?q=1", 777001),
    ("http://rulate.ru/book/34", 34),
    ("https://tl.rulate.ru/book/777001/stat", None),
    ("https://tl.rulate.ru/book/777001/edit/info", None),
    ("https://tl.rulate.ru/book/777001/23778/ready_new", None),
    ("https://tl.rulate.ru/book/777001/members", None),
    ("https://tl.rulate.ru.evil/book/777001", None),
    ("https://tl.rulate.ru@evil.test/book/777001", None),
    ("https://evil.test@tl.rulate.ru/book/777001", None),
    ("https://tl.rulate.ru/book/777001/notfound", None),
])
def test_only_canonical_main_book_url_is_eligible(url, book_id):
    assert main_rulate_book_id(url) == book_id


def test_every_shared_browser_goto_collects_without_second_navigation(store):
    db, _aid, pid = store
    page = FakePage(book_html(), raw_value="6 чел. (в избранном - 0)")
    profiled_page_goto(page, BOOK_URL, wait_until="domcontentloaded")
    assert page.goto_calls == [BOOK_URL]
    assert page.eval_calls == 1
    assert page.content_calls == 0
    assert current_count(db, pid) == 6
    assert db.get_project(pid)["rulate_bookmark_checked_at"]

    # Re-opening changes the value; unlike normal metadata collection, no TOC
    # or cover job needs to run for this to happen.
    page.raw_value = "0 чел. (в избранном - 200)"
    profiled_page_goto(page, BOOK_URL)
    assert current_count(db, pid) == 0
    assert page.goto_calls == [BOOK_URL, BOOK_URL]
    # Same number should not produce a write or flush every time a tab opens.
    total_changes = db._conn.total_changes
    profiled_page_goto(page, BOOK_URL)
    assert db._conn.total_changes == total_changes


def test_dom_fallback_handles_book_detail_table_as_sibling(store):
    db, _aid, pid = store
    page = FakePage(book_html("125 чел. (в избранном - 3)", external_table=True))
    assert record_bookmark_from_page(page, BOOK_URL) is None  # page is about:blank
    page.goto(BOOK_URL)
    assert record_bookmark_from_page(page, BOOK_URL) == 125
    assert current_count(db, pid) == 125
    assert page.content_calls == 1


def test_absent_or_redirected_book_page_never_overwrites_previous_value(store):
    db, _aid, pid = store
    assert record_bookmark_from_html(BOOK_URL, book_html("0 чел.")) == 0
    page = FakePage(book_html("999 чел."), initial_url="https://tl.rulate.ru/users/login")
    assert record_bookmark_from_page(page, BOOK_URL) is None
    assert page.eval_calls == 0
    page.goto(BOOK_URL)
    page.html = '<html><div id="Info">Server unavailable</div></html>'
    assert record_bookmark_from_page(page, BOOK_URL) is None
    assert current_count(db, pid) == 0


def test_http_capture_updates_existing_book_with_no_additional_get(store):
    db, _aid, pid = store
    assert record_bookmark_from_html(BOOK_URL, book_html("43 чел.")) == 43
    assert current_count(db, pid) == 43
    assert record_bookmark_from_html(BOOK_URL + "/stat", book_html("700 чел.")) is None
    assert current_count(db, pid) == 43
    assert record_bookmark_from_html("https://rulate.ru/book/777001", book_html("49 чел.")) == 49
    assert current_count(db, pid) == 49


def test_resolver_keeps_count_for_brand_new_book(store):
    db, _aid, pid = store
    info = parse_rulate_project_html(raw_url=BOOK_URL, html_text=book_html("12 чел."))
    assert info.bookmark_count == 12
    # Same call as the main window uses once the project row has been created.
    assert db.update_rulate_bookmark_by_site_id(info.book_id, info.bookmark_count)
    assert current_count(db, pid) == 12


def test_cover_refresh_reuses_its_downloaded_html(store, monkeypatch):
    from full_cycle_app.advertising.cover_refresh import refresh_ad_pool_covers
    db, _aid, pid = store
    calls = []
    def fake_get(url, **kwargs):
        calls.append(url)
        return SimpleNamespace(
            url=url,
            text=book_html("144 чел."),
            raise_for_status=lambda: None,
        )
    monkeypatch.setattr("full_cycle_app.advertising.cover_refresh.requests.get", fake_get)
    projects = [db.get_project(pid)]
    result, _updates, failed = refresh_ad_pool_covers(projects, max_workers=1)
    assert failed == 0
    assert calls == [BOOK_URL]
    assert current_count(db, pid) == 144
    assert result[0]["rulate_bookmark_count"] == 144


def test_detail_parser_ignores_ads_even_if_main_info_is_missing():
    assert extract_rulate_bookmark_count_from_html(book_html("17 чел.", external_table=True)) == 17
    assert extract_rulate_bookmark_count_from_html(
        '<h1>Book</h1><aside class="recommendations">'
        '<dl class="info"><dt>В закладках:</dt><dd>999 чел.</dd></dl></aside>'
        '<div id="Info">Нет данных</div>'
    ) is None
    assert extract_rulate_bookmark_count_from_html(
        '<h1>Book</h1><dl class="info"><dt>В закладках:</dt><dd>0 чел.</dd></dl>'
    ) == 0


def test_snapshot_fallback_uses_same_html_not_second_http_request():
    html = book_html("18 чел.", external_table=True)
    class SnapshotPage(FakePage):
        def evaluate(self, js):
            self.eval_calls += 1
            return {"siteStatus": "", "coverUrl": "", "items": [], "bookmarkCount": None, "bookDetected": False}
    page = SnapshotPage(html)
    snapshot = collect_rulate_book_page_snapshot(page)
    assert snapshot["bookmarkCount"] == 18
    assert snapshot["bookDetected"] is True
    assert page.content_calls == 1


def test_browser_bookmark_javascript_parses_safely_in_node():
    """Execute the actual injected JavaScript to prevent another SyntaxError."""
    import json
    import shutil
    import subprocess
    from full_cycle_app.rulate.bookmark_monitor import _BOOKMARK_TEXT_JS

    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is not installed")
    driver = r"""
const vm = require('vm');
const fs = require('fs');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
for (const entry of input.cases) {
  const makeInfo = (value, excluded) => {
    const dd = { tagName: 'DD', innerText: value };
    const dt = { innerText: 'В закладках:', nextElementSibling: dd };
    return {
      querySelectorAll: selector => selector === 'dt' ? [dt] : [],
      closest: () => excluded ? {} : null,
    };
  };
  const ad = makeInfo('999 чел.', true);
  const real = entry.value === null ? null : makeInfo(entry.value, false);
  const safe = real ? [ad, real] : [ad];
  const realRoot = { contains: table => table === real };
  const doc = {
    querySelectorAll: selector => selector === 'dl.info' ? safe : [],
    querySelector: selector => {
      if (selector === 'h1') return {};
      if (selector === '#Info') return entry.nested ? realRoot : null;
      if (selector === 'main') return entry.main ? realRoot : null;
      return null;
    },
  };
  const text = vm.runInNewContext('(' + input.js + ')', {document: doc})();
  if (text !== entry.value) throw Error('Actual: ' + text + '; expected: ' + entry.value);
}
"""
    result = subprocess.run(
        [node, "-e", driver],
        input=json.dumps({"js": _BOOKMARK_TEXT_JS, "cases": [
            {"value": "13 чел. (в избранном - 0)", "nested": True, "main": False},
            {"value": "0 чел. (в избранном - 13)", "nested": False, "main": True},
            {"value": "1 234 чел.", "nested": False, "main": False},
            {"value": None, "nested": False, "main": False},
        ]}),
        text=True, capture_output=True,
    )
    assert result.returncode == 0, result.stderr


def test_manual_browser_clicks_capture_new_book_tabs(store, monkeypatch):
    """Exercise the actual manual-browser watcher without needing Windows/Qt."""
    import importlib
    import sys
    import types
    from pathlib import Path

    db, _aid, pid = store
    signals = []

    class DummySignal:
        def emit(self, *args):
            signals.append(args)

    qt = types.ModuleType("PyQt6")
    qtcore = types.ModuleType("PyQt6.QtCore")
    qtcore.QThread = type("QThread", (), {})
    qtcore.pyqtSignal = lambda *args, **kwargs: DummySignal()
    monkeypatch.setitem(sys.modules, "PyQt6", qt)
    monkeypatch.setitem(sys.modules, "PyQt6.QtCore", qtcore)
    # Avoid leaving a module that was imported using the test's minimal Qt stub.
    sys.modules.pop("full_cycle_app.rulate.profile_browser", None)
    try:
        module = importlib.import_module("full_cycle_app.rulate.profile_browser")
        worker = module.RulateProfileBrowserWorker.__new__(module.RulateProfileBrowserWorker)
        first = FakePage(book_html("19 чел."), initial_url=BOOK_URL, raw_value="19 чел.")
        context = SimpleNamespace(pages=[first])
        worker._inspect_open_book_pages(context)
        assert signals == [(777001, 19)]
        assert current_count(db, pid) == 19
        worker._inspect_open_book_pages(context)
        assert signals == [(777001, 19)]

        # A manual link navigates the same tab off-site, then back to the book.
        first.url = "https://tl.rulate.ru/book/777001/stat"
        worker._inspect_open_book_pages(context)
        first.url = BOOK_URL
        first.raw_value = "20 чел."
        worker._inspect_open_book_pages(context)
        assert signals[-1] == (777001, 20)
        assert current_count(db, pid) == 20
    finally:
        sys.modules.pop("full_cycle_app.rulate.profile_browser", None)


def test_main_window_registers_bookmark_updates_for_manual_chrome():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "src" / "full_cycle_app"
    shell = (root / "ui/main_window/shell.py").read_text(encoding="utf-8")
    actions = (root / "ui/main_window/account_sync.py").read_text(encoding="utf-8")
    assert "register_bookmark_store(self._project_store)" in shell
    assert "worker.bookmark_seen.connect(self._on_profile_browser_bookmark_seen)" in actions
    assert "self._projects_model.upsert_row(row)" in actions
    assert "_account_projects_all_rows" in actions
