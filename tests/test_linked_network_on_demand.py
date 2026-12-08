"""Offline planning and per-book access checks without a 200-page initial scan."""
from __future__ import annotations

import ast
from contextlib import contextmanager
from pathlib import Path

import pytest

from full_cycle_app.linked_network import browser
from full_cycle_app.linked_network.core import build_plan
from full_cycle_app.linked_network.repository import NetworkStore


def _books(count):
    return [{'book_id': i, 'title': f'Книга {i}'} for i in range(1, count + 1)]


def _mock_browser(monkeypatch, tmp_path):
    monkeypatch.setattr(browser, 'get_shared_profile_dir', lambda *a, **k: tmp_path)
    @contextmanager
    def fake_browser(*args, **kwargs):
        yield None, object()
    monkeypatch.setattr(browser, 'managed_chrome_profile', fake_browser)


def test_offline_plan_for_200_does_not_need_remote_state():
    books = _books(200)
    plan = build_plan(books, observed={b['book_id']: set() for b in books})
    assert len(plan.add) == 1200
    assert plan.diameter == 3
    assert not plan.remove


def test_ui_calculate_does_not_require_full_scan():
    src = Path(__file__).resolve().parents[1] / 'src/full_cycle_app/linked_network/ui.py'
    text = src.read_text(encoding='utf-8')
    tree = ast.parse(text)
    nodes = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == 'calculate']
    assert len(nodes) == 1
    fn = ast.get_source_segment(text, nodes[0])
    assert 'if not self._scan_id or self._busy()' not in fn
    assert "self._request_plan(self._books, mode='all'" in fn
    assert 'snapshot_complete' in (src.parent / 'planning.py').read_text(encoding='utf-8')
    assert 'self._books' in fn
    assert 'strict_snapshot=self._snapshot_complete' in text
    assert 'Дополнительно: сверить все' in text
    assert 'Проверить доступ к книге' in text


def test_403_identifies_book_and_manual_check_address():
    class Reply:
        status = 403
    class Page:
        url = 'https://erolate.org/book/2052/connected'
    with pytest.raises(browser.ConnectedError) as exc:
        browser._check_url_and_response(Page(), 'erolate', Reply(), 2052)
    message = str(exc.value)
    assert 'HTTP 403' in message
    assert '#2052' in message
    assert 'https://erolate.org/book/2052/connected' in message
    assert 'Chrome-профиле' in message


def test_probe_reads_only_selected_book_without_mutating(tmp_path, monkeypatch):
    _mock_browser(monkeypatch, tmp_path)
    requested = []
    monkeypatch.setattr(browser, '_open_connected', lambda _page, site, source:
                        requested.append((site, source)) or {})
    repo = NetworkStore(tmp_path / 'probe.sqlite3')
    try:
        worker = browser.ConnectedProbeWorker(site='erolate',scope_id=9,
            account={'id': 3, 'login': 'test'},books=[{'book_id':2130,'title':'test'}],
            store=repo)
        worker.run()
        assert requested == [('erolate', 2130)]
        assert repo.managed('erolate',9) == {}
        assert repo.recent('erolate',9) == []
    finally:
        repo.close()


def test_add_only_reads_book_once_skips_existing_and_adds_one(tmp_path,monkeypatch):
    _mock_browser(monkeypatch,tmp_path)
    remote = {2130:{2052:{'row_index':0}, 2100:{'row_index':1}}}
    reads=[]
    added=[]
    def read(_page, site, source):
        reads.append(source)
        return dict(remote[source])
    def add(_page, site, source, target):
        added.append((source,target))
        remote[source][target]={'row_index':len(remote[source])}
        return dict(remote[source])
    monkeypatch.setattr(browser, '_open_connected', read)
    monkeypatch.setattr(browser, '_add_link', add)
    repo=NetworkStore(tmp_path/'add.sqlite3')
    try:
        worker=browser.ConnectedSyncWorker(site='erolate',scope_id=9,
            account={'id': 3, 'login': 'test'},books=[{'book_id':2130,'title':'test'}],
            store=repo, strict_snapshot=False,scan_id='on-demand',observed={},
            operations=[('add',2130,2052),('add',2130,3000)],pause=0)
        worker.run()
        assert reads == [2130] # not a full 200-book inventory
        assert added == [(2130,3000)]
        assert repo.managed('erolate',9) == {2130:{3000}} # original 2052 stays manual
        assert repo.verified_snapshot('erolate',9,[2130],'on-demand') == {2130:{2052,2100,3000}}
    finally:
        repo.close()


def test_add_only_stops_at_capacity_and_does_not_delete(tmp_path,monkeypatch):
    _mock_browser(monkeypatch,tmp_path)
    existing={i:{'row_index':i} for i in range(10,18)}
    monkeypatch.setattr(browser, '_open_connected', lambda *a,**k:dict(existing))
    attempts=[]
    monkeypatch.setattr(browser, '_add_link', lambda *a,**k:attempts.append('add'))
    repo=NetworkStore(tmp_path/'cap.sqlite3')
    try:
        worker=browser.ConnectedSyncWorker(site='rulate',scope_id=6,
            account={'id': 6, 'login': 'test'},books=_books(3),
            store=repo, strict_snapshot=False,scan_id='on-demand',observed={},
            operations=[('add',2130,3000)])
        worker.run()
        assert not attempts
        assert not repo.managed('rulate',6)
        assert 'уже 8 связей' in repo.recent('rulate',6)[0]['detail']
    finally:
        repo.close()


def test_add_only_rejects_any_deletion_without_full_snapshot(tmp_path,monkeypatch):
    _mock_browser(monkeypatch,tmp_path)
    touched=[]
    monkeypatch.setattr(browser, '_open_connected', lambda *a,**k:touched.append('read'))
    monkeypatch.setattr(browser, '_remove_link', lambda *a,**k:touched.append('delete'))
    repo=NetworkStore(tmp_path/'del.sqlite3')
    try:
        worker=browser.ConnectedSyncWorker(site='erolate',scope_id=9,
            account={'id':3,'login':'test'}, books=_books(3),store=repo,
            strict_snapshot=False,scan_id='on-demand',observed={},
            operations=[('remove',1,2)])
        worker.run()
        assert touched==[]
    finally:
        repo.close()
