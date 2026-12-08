"""Repeated Rulate /connected rows are legitimate and must not break scans."""
from contextlib import contextmanager
import pytest
from full_cycle_app.linked_network import browser
from full_cycle_app.linked_network.core import build_selected_plan
from full_cycle_app.linked_network.planning import PlanRequest, compute_plan
from full_cycle_app.linked_network.repository import NetworkStore


def payload():
    return {'form_ready': True, 'form_action': '/book/10/connected', 'rows': [
        {'row_index': 0, 'href': '/book/20/', 'delete_id': '100',
         'delete_action': '/book/10/connected?delete=100'},
        {'row_index': 1, 'href': '/book/20/', 'delete_id': '101',
         'delete_action': '/book/10/connected?delete=101'},
        {'row_index': 2, 'href': '/book/30/', 'delete_id': '102',
         'delete_action': '/book/10/connected?delete=102'},
    ]}


def test_parse_counts_physical_rows_and_blocks_ambiguous_delete():
    links = browser.parse_connected_payload('rulate', 10, payload())
    assert set(links) == {20, 30}
    assert links[20]['row_count'] == 2 and links[20]['row_indices'] == [0, 1]
    assert links[20]['delete_id'] == '' and links[20]['delete_action'] == ''
    assert links[30]['delete_id'] == '102'
    assert browser.occupied_rows(links) == 3
    with pytest.raises(browser.ConnectedError, match='несколько строк'):
        browser._remove_link(None, 'rulate', 10, 20, links[20])


def test_rows_survive_sqlite_restart_and_graph_stays_unique(tmp_path):
    path = tmp_path / 'network.db'
    db = NetworkStore(path)
    key = db.begin_group_scan('rulate', 77, [10, 20], 'scan-dupes')
    links = browser.parse_connected_payload('rulate', 10, payload())
    for bid, rows in [(10, links), (20, [10])]:
        db.mark_snapshot('rulate', 77, bid, rows, 'scan-dupes')
        db.mark_group_scan_row('rulate', 77, key, bid, rows, 'scan-dupes')
    assert db.finish_group_scan('rulate', 77, [10, 20], 'scan-dupes') == {10: {20, 30}, 20: {10}}
    assert db.verified_snapshot('rulate', 77, [10, 20], 'scan-dupes') == {10: {20, 30}, 20: {10}}
    db.close()
    db = NetworkStore(path)
    assert db.group_row_multiplicities('rulate', 77, [10, 20], 'scan-dupes') == {
        10: {20: 2, 30: 1}, 20: {10: 1}}
    with pytest.raises(ValueError, match='другому проходу'):
        db.group_row_multiplicities('rulate', 77, [10, 20], 'wrong')
    db.close()


def test_planner_does_not_use_duplicate_rows_as_free_slots():
    books = [{'book_id': i, 'title': str(i)} for i in (1, 2, 3)]
    observed = {1: {2, -101, -102, -103, -104, -105, -106},
                2: {1, -201, -202, -203, -204, -205, -206, -207}, 3: {1}}
    assert (1, 3) in build_selected_plan(books, observed=observed).add
    plan = build_selected_plan(books, observed=observed, occupied_rows={1: 8, 2: 8, 3: 1})
    assert plan.unreachable > 0 and not plan.add and not plan.remove


def test_second_pass_detects_changed_duplicate_count_before_post(tmp_path, monkeypatch):
    db = NetworkStore(tmp_path / 'network.db')
    key = db.begin_group_scan('rulate', 77, [10, 20], 's1')
    first = browser.parse_connected_payload('rulate', 10, payload())
    second = {10: {'row_count': 1, 'row_index': 0}}
    db.mark_group_scan_row('rulate', 77, key, 10, first, 's1')
    db.mark_group_scan_row('rulate', 77, key, 20, second, 's1')
    db.finish_group_scan('rulate', 77, [10, 20], 's1')
    @contextmanager
    def fake_browser(_self):
        yield None, object()
    monkeypatch.setattr(browser.ConnectedSyncWorker, '_browser', fake_browser)
    monkeypatch.setattr(browser.ConnectedSyncWorker, '_open_with_manual_recovery',
        lambda _self, page, src: {20: {'row_count': 1}, 30: {'row_count': 1}} if src == 10 else second)
    writes, errors = [], []
    monkeypatch.setattr(browser, '_add_link', lambda *args: writes.append(True))
    worker = browser.ConnectedSyncWorker(
        site='rulate', scope_id=77, account={'id': 1},
        books=[{'book_id': 10}, {'book_id': 20}], store=db,
        operations=[('add', 10, 20)], observed={10: {20, 30}, 20: {10}},
        scan_id='s1', strict_snapshot=True, internal_only=True,
        verify_all_sources=True, group_key=key)
    class Signal:
        def emit(self, value): errors.append(value)
    worker.failed = Signal()
    worker.run()
    assert not writes and errors and 'число строк' in errors[0]
    db.close()


def test_background_planner_receives_saved_duplicate_counts(tmp_path):
    db = NetworkStore(tmp_path / 'network.db')
    ids = [1, 2, 3]
    key = db.begin_group_scan('rulate', 70, ids, 'scan1')
    first = {2: {'row_count': 2}, **{-i: {'row_count': 1} for i in range(101, 107)}}
    full_second = {1: {'row_count': 1}, **{-i: {'row_count': 1} for i in range(201, 208)}}
    for bid, rows in [(1, first), (2, full_second), (3, {1: {'row_count': 1}})]:
        db.mark_group_scan_row('rulate', 70, key, bid, rows, 'scan1')
    db.finish_group_scan('rulate', 70, ids, 'scan1')
    request = PlanRequest(token=1, site='rulate', scope_id=70,
        books=tuple({'book_id': bid, 'title': str(bid)} for bid in ids),
        mode='selected', scan_id='scan1', scan_members=frozenset(ids),
        snapshot_complete=True, observed={})
    result = compute_plan(db, request)
    assert result.plan.unreachable > 0 and not result.plan.add
    db.close()


def test_first_pass_tolerates_duplicate_rows_and_reports_them(tmp_path, monkeypatch):
    db = NetworkStore(tmp_path / 'network.db')
    key = db.begin_group_scan('rulate', 5, [10, 20], 'scan1')
    links = browser.parse_connected_payload('rulate', 10, payload())
    @contextmanager
    def fake_browser(_self):
        yield None, object()
    monkeypatch.setattr(browser.ConnectedScanWorker, '_browser', fake_browser)
    monkeypatch.setattr(browser, '_open_connected',
                        lambda page, site, source: links if source == 10 else {})
    worker = browser.ConnectedScanWorker(site='rulate', scope_id=5,
        account={'id': 1}, books=[{'book_id': 10}, {'book_id': 20}],
        store=db, scan_id='scan1', group_key=key)
    logs, failures, completions = [], [], []
    class Signal:
        def __init__(self, destination): self.destination = destination
        def emit(self, *args): self.destination.append(args)
    worker.log = Signal(logs)
    worker.failed = Signal(failures)
    worker.finished_work = Signal(completions)
    worker.run()
    assert not failures and len(completions) == 1
    assert logs and 'повторных строк' in logs[0][0]
    db.finish_group_scan('rulate', 5, [10, 20], 'scan1')
    assert db.group_row_multiplicities('rulate', 5, [10, 20], 'scan1')[10][20] == 2
    db.close()


def test_one_click_never_posts_when_duplicates_occupy_all_slots(tmp_path, monkeypatch):
    db = NetworkStore(tmp_path / 'network.db')
    # Seven distinct targets, but the first target has two physical rows.
    actual = {20: {'row_count': 2}}
    actual.update({-i: {'row_count': 1} for i in range(101, 107)})
    @contextmanager
    def fake_browser(_self):
        yield None, object()
    monkeypatch.setattr(browser.ConnectedSyncWorker, '_browser', fake_browser)
    monkeypatch.setattr(browser.ConnectedSyncWorker, '_open_with_manual_recovery',
                        lambda _self, page, source: actual)
    writes = []
    monkeypatch.setattr(browser, '_add_link', lambda *args: writes.append(args))
    worker = browser.ConnectedSyncWorker(site='rulate', scope_id=5, account={'id': 1},
        books=[{'book_id': 10}], store=db, operations=[('add', 10, 30)],
        observed={}, scan_id='old', strict_snapshot=False)
    errors = []
    class Signal:
        def emit(self, message): errors.append(message)
    worker.failed = Signal()
    worker.run()
    assert not writes and errors and 'уже 8 связей' in errors[0]
    db.close()


def test_second_pass_unchanged_duplicate_counts_still_succeeds(tmp_path, monkeypatch):
    db = NetworkStore(tmp_path / 'network.db')
    key = db.begin_group_scan('rulate', 5, [10, 20], 'verified')
    first = {20: {'row_count': 2}}
    second = {10: {'row_count': 1}}
    db.mark_group_scan_row('rulate', 5, key, 10, first, 'verified')
    db.mark_group_scan_row('rulate', 5, key, 20, second, 'verified')
    db.finish_group_scan('rulate', 5, [10, 20], 'verified')
    @contextmanager
    def fake_browser(_self):
        yield None, object()
    monkeypatch.setattr(browser.ConnectedSyncWorker, '_browser', fake_browser)
    monkeypatch.setattr(browser.ConnectedSyncWorker, '_open_with_manual_recovery',
                        lambda _self, page, source: first if source == 10 else second)
    worker = browser.ConnectedSyncWorker(site='rulate', scope_id=5, account={'id': 1},
        books=[{'book_id': 10}, {'book_id': 20}], store=db, operations=[],
        observed={10: {20}, 20: {10}}, scan_id='verified',
        strict_snapshot=True, internal_only=True, verify_all_sources=True,
        group_key=key)
    failures, completed = [], []
    class Signal:
        def __init__(self, out): self.out = out
        def emit(self, value): self.out.append(value)
    worker.failed = Signal(failures)
    worker.finished_work = Signal(completed)
    worker.run()
    assert not failures and completed and completed[0]['verified_sources'] == 2
    db.close()
