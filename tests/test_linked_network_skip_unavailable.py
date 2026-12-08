"""An inaccessible /connected is skipped in pass 1, never considered empty."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

import pytest

from full_cycle_app.linked_network import browser
from full_cycle_app.linked_network.core import build_selected_plan
from full_cycle_app.linked_network.planning import PlanRequest, compute_plan
from full_cycle_app.linked_network.repository import NetworkStore


def books(*ids):
    return [{'book_id': bid, 'title': f'Book #{bid}'} for bid in ids]


class Signal:
    def __init__(self):
        self.calls = []

    def emit(self, *args):
        self.calls.append(args[0] if len(args) == 1 else args)


def install_fake_chrome(monkeypatch):
    @contextmanager
    def fake_browser(self):
        yield None, object()
    monkeypatch.setattr(browser.ConnectedScanWorker, '_browser', fake_browser)
    monkeypatch.setattr(browser.ConnectedSyncWorker, '_browser', fake_browser)
    monkeypatch.setattr(browser.ConnectedScanWorker, '_pause', lambda self: None)
    monkeypatch.setattr(browser.ConnectedSyncWorker, '_pause', lambda self: None)


def test_unavailable_book_is_skipped_and_never_scheduled_for_links(tmp_path, monkeypatch):
    db = NetworkStore(tmp_path / 'network.db')
    install_fake_chrome(monkeypatch)
    source_ids = [10, 20, 30, 40]
    group_key = db.begin_group_scan('rulate', 11, source_ids, 'scan-403')
    visited = []
    remote = {10: {20: {'row_count': 1}, 30: {'row_count': 1}},
              30: {10: {'row_count': 1}},
              40: {10: {'row_count': 1}}}

    def read(page, site, bid):
        visited.append(bid)
        if bid == 20:
            raise browser.ConnectedAccessError('HTTP 403 book #20')
        return dict(remote[bid])

    monkeypatch.setattr(browser, '_open_connected', read)
    w = browser.ConnectedScanWorker(
        site='rulate', scope_id=11, account={'id': 11},
        books=books(*source_ids), store=db,
        scan_id='scan-403', group_key=group_key)
    w.failed, w.log, w.scanned, w.finished_work = (Signal() for _ in range(4))
    w.run()
    assert visited == source_ids
    assert not w.failed.calls
    assert len(w.scanned.calls) == 4
    assert w.finished_work.calls[0]['count'] == 3
    assert w.finished_work.calls[0]['skipped'] == [20]
    assert any('Пропуск книги #20' in line for line in w.log.calls)
    assert db.scan_skips('rulate',11,'scan-403') == {20:'HTTP 403 book #20'}
    snap = db.finish_group_scan('rulate',11,source_ids,'scan-403')
    assert set(snap) == {10,30,40}
    assert 20 in snap[10]  # Occupies real outgoing slot of #10 only.
    meta, group_snapshot = db.group_snapshot('rulate',11,source_ids)
    assert group_snapshot == snap
    assert meta['skipped'] == {20:'HTTP 403 book #20'}
    request = PlanRequest(
        token=1,site='rulate',scope_id=11,books=tuple(books(*source_ids)),
        mode='selected',scan_id='scan-403',scan_members=frozenset(source_ids),
        snapshot_complete=True,observed={})
    result = compute_plan(db,request)
    assert result.verified
    assert set(result.plan.links) == {10,30,40}
    assert all(20 not in (source,target) for source,target in result.plan.add)
    assert set(db.group_row_multiplicities('rulate',11,set(snap),'scan-403',
                                              group_key=group_key)) == set(snap)

    # Pass 2 checks the available sources only. Skipped #20 isn't navigated
    # and no operation can target it.
    second_visited = []
    monkeypatch.setattr(browser.ConnectedSyncWorker, '_open_with_manual_recovery',
                        lambda self,page,src: second_visited.append(src) or remote[src])
    monkeypatch.setattr(browser, '_add_link',
                        lambda page,site,source,target: remote[source].update({target:{'row_count':1}}) or dict(remote[source]))
    worker = browser.ConnectedSyncWorker(
        site='rulate',scope_id=11,account={'id':11},
        books=books(*snap),store=db,
        operations=[('add',s,t) for s,t in result.plan.add],
        observed=snap, scan_id='scan-403',strict_snapshot=True,
        internal_only=True,verify_all_sources=True,group_key=group_key)
    worker.failed, worker.progress, worker.source_checked, worker.finished_work = (Signal() for _ in range(4))
    worker.run()
    assert not worker.failed.calls
    assert set(second_visited) == {10,30,40} and 20 not in second_visited
    assert worker.finished_work.calls[0]['verified_sources'] == 3
    final = worker.finished_work.calls[0]['observed']
    assert 20 not in final and 20 in final[10]  # Reference counts, not a graph member.
    edges = {(s,t) for s in final for t in final[s] if t in final}
    db.finish_group('rulate',11,source_ids,'scan-403',edges,active_book_ids=final)
    assert db.group('rulate',11,source_ids)['status'] == 'complete'
    db.close()


def test_skip_persists_and_resuming_does_not_rescan_inaccessible(tmp_path):
    db = NetworkStore(tmp_path/'network.db')
    ids=[1,2,3,4]
    key=db.begin_group_scan('rulate',5,ids,'original')
    db.mark_group_scan_row('rulate',5,key,1,{2:{}},'original')
    db.mark_scan_skipped('rulate',5,2,'original','HTTP 403')
    scan_id,complete = db.resumable_group_scan('rulate',5,ids)
    assert scan_id == 'original'
    assert complete == {1,2}
    for source in (3,4):
        db.mark_group_scan_row('rulate',5,key,source,{},'original')
    snap=db.finish_group_scan('rulate',5,ids,'original')
    assert snap=={1:{2},3:set(),4:set()}
    assert db.resumable_group_scan('rulate',5,ids) is None
    db.close()
    reopened=NetworkStore(tmp_path/'network.db')
    assert reopened.scan_skips('rulate',5,'original')=={2:'HTTP 403'}
    assert reopened.group_snapshot('rulate',5,ids)[1]==snap
    reopened.close()


@pytest.mark.parametrize('code', [401,403,404,410])
def test_known_unavailable_status_is_classified_as_skippable(code):
    class Page:
        url = 'https://tl.rulate.ru/book/142217/connected'
    class Response:
        status = code
    with pytest.raises(browser.ConnectedAccessError, match=f'HTTP {code}'):
        browser._check_url_and_response(Page(),'rulate',Response(),142217)


@pytest.mark.parametrize('code', [429,500,503])
def test_rate_limits_and_outages_are_not_skipped(code):
    class Page:
        url = 'https://tl.rulate.ru/book/142217/connected'
    class Response:
        status = code
    with pytest.raises(browser.ConnectedError) as exc:
        browser._check_url_and_response(Page(),'rulate',Response(),142217)
    assert not isinstance(exc.value,browser.ConnectedAccessError)


def test_parser_corruption_still_blocks_scan(tmp_path,monkeypatch):
    db=NetworkStore(tmp_path/'network.db')
    install_fake_chrome(monkeypatch)
    key=db.begin_group_scan('rulate',5,[1,2],'scan')
    monkeypatch.setattr(browser,'_open_connected',
                        lambda page,site,source: (_ for _ in ()).throw(
                            browser.ConnectedError('Invalid table structure')))
    worker=browser.ConnectedScanWorker(site='rulate',scope_id=5,account={'id':5},
        books=books(1,2),store=db,group_key=key,scan_id='scan')
    worker.failed,worker.finished_work=Signal(),Signal()
    worker.run()
    assert worker.failed.calls and not worker.finished_work.calls
    assert db.scan_skips('rulate',5,'scan') == {}
    with pytest.raises(ValueError,match='не все книги'):
        db.finish_group_scan('rulate',5,[1,2],'scan')
    db.close()


def test_one_available_book_does_not_become_a_fake_network(tmp_path):
    db=NetworkStore(tmp_path/'network.db')
    ids=[1,2,3]
    key=db.begin_group_scan('rulate',4,ids,'single')
    db.mark_scan_skipped('rulate',4,1,'single','HTTP 403')
    db.mark_scan_skipped('rulate',4,2,'single','HTTP 403')
    db.mark_group_scan_row('rulate',4,key,3,{},'single')
    assert db.finish_group_scan('rulate',4,ids,'single') == {3:set()}
    request=PlanRequest(token=1,site='rulate',scope_id=4,
        books=tuple(books(*ids)),mode='selected',scan_id='single',
        scan_members=frozenset(ids),snapshot_complete=True,observed={})
    with pytest.raises(ValueError,match='меньше двух'):
        compute_plan(db,request)
    with pytest.raises(ValueError,match='пропущенными'):
        db.finish_group('rulate',4,ids,'single',set(),active_book_ids={3})
    db.close()


def test_full_verified_scan_excludes_skipped_from_plan(tmp_path):
    db=NetworkStore(tmp_path/'network.db')
    ids=[1,2,3,4]
    for source in (1,3,4):
        db.mark_snapshot('rulate',5,source,{},'all')
    db.mark_scan_skipped('rulate',5,2,'all','HTTP 403')
    observed=db.verified_snapshot('rulate',5,ids,'all')
    assert set(observed)=={1,3,4}
    req=PlanRequest(token=1,site='rulate',scope_id=5,
        books=tuple(books(*ids)),mode='all',scan_id='all',
        scan_members=frozenset(ids),snapshot_complete=True,observed={})
    result=compute_plan(db,req)
    assert result.verified and set(result.plan.links)=={1,3,4}
    db.close()


def test_pass2_newly_denied_book_stops_without_dangerous_post_or_dialog(tmp_path, monkeypatch):
    db = NetworkStore(tmp_path/'network.db')
    source_ids=[1,2,3]
    key=db.begin_group_scan('rulate',5,source_ids,'saved')
    for source in source_ids:
        db.mark_group_scan_row('rulate',5,key,source,{},'saved')
    db.finish_group_scan('rulate',5,source_ids,'saved')
    install_fake_chrome(monkeypatch)
    visited=[]
    def open_book(self, page, source):
        visited.append(source)
        if source == 2:
            raise browser.ConnectedAccessError('HTTP 403')
        return {}
    monkeypatch.setattr(browser.ConnectedSyncWorker,'_open_with_manual_recovery',open_book)
    writes=[]
    monkeypatch.setattr(browser,'_add_link',lambda *args: writes.append(args))
    worker=browser.ConnectedSyncWorker(
        site='rulate',scope_id=5,account={'id':5},
        books=books(*source_ids),store=db,
        operations=[('add',2,1)],observed={1:set(),2:set(),3:set()},
        scan_id='saved',strict_snapshot=True,internal_only=True,
        verify_all_sources=True,group_key=key)
    worker.failed,worker.log,worker.finished_work=Signal(),Signal(),Signal()
    worker.run()
    assert visited==[1,2]
    assert not worker.failed.calls and not writes
    state=worker.finished_work.calls[0]
    assert state['stopped'] is True
    assert state['unavailable_during_apply']==2
    assert db.group('rulate',5,source_ids)['status']=='scanned'  # UI marks partial.
    db.close()


def test_a_skipped_book_is_not_blacklisted_for_future_scans(tmp_path):
    db=NetworkStore(tmp_path/'network.db')
    ids=[1,2,3]
    first=db.begin_group_scan('rulate',5,ids,'first')
    for source in (1,3):
        db.mark_group_scan_row('rulate',5,first,source,{},'first')
    db.mark_scan_skipped('rulate',5,2,'first','HTTP 403')
    db.finish_group_scan('rulate',5,ids,'first')
    second=db.begin_group_scan('rulate',5,ids,'second')
    for source in ids:
        db.mark_group_scan_row('rulate',5,second,source,{},'second')
    assert set(db.finish_group_scan('rulate',5,ids,'second'))==set(ids)
    assert db.group_snapshot('rulate',5,ids)[0]['skipped']=={}
    assert db.scan_skips('rulate',5,'first') == {2:'HTTP 403'}
    db.close()
