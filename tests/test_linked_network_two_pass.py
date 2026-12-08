"""Two-pass selected-network acceptance: snapshots, planning, mutations, and isolation."""
from __future__ import annotations

import ast
from contextlib import contextmanager
from pathlib import Path

import pytest

from full_cycle_app.linked_network.core import build_selected_plan, distances
from full_cycle_app.linked_network.selected_planner import essential_managed_edges
from full_cycle_app.linked_network.repository import NetworkStore
from full_cycle_app.linked_network import browser


def books(*ids):
    return [{'book_id':i,'title':f'Книга {i}'} for i in ids]


def plan(existing, max_links=8):
    return build_selected_plan(books(*existing),observed=existing,max_links=max_links)


@pytest.mark.parametrize('existing, expected', [
    ({1:{3}, 2:{1}, 3:{2}}, 0),
    ({1:{2}, 2:{3}, 3:{1}, 4:{1}}, 1),
    ({1:{2}, 2:{1}, 3:{4}, 4:{3}}, 2),
    ({1:set(),2:set(),3:set(),4:set(),5:set()}, 7),
])
def test_reuses_existing_edges_without_forced_id_ring(existing, expected):
    calculated=plan(existing)
    assert len(calculated.add)==expected or (len(existing)==5 and
                                            len(calculated.add) <= expected)
    assert calculated.remove==()
    assert calculated.unreachable==0
    assert calculated.diameter <= 3
    for source, targets in existing.items():
        assert targets <= calculated.links[source]
    assert all(s in existing and t in existing for s,t in calculated.add)


def test_one_missing_edge_is_not_misclassified_as_impossible():
    existing={1:{2,-11,-12,-13,-14,-15,-16,-17},
              2:{3,-21,-22,-23,-24,-25,-26,-27},
              3:{1,-31,-32,-33,-34,-35,-36},
              4:{1,-41,-42,-43,-44,-45,-46,-47}}
    calculated=plan(existing)
    assert calculated.unreachable==0
    assert calculated.add==((3,4),)
    assert calculated.diameter<=3


def test_existing_overlimit_is_preserved_not_rejected():
    existing={1:{2} | set(range(100,116)),2:{3},3:{1}}
    calculated=plan(existing)
    assert not calculated.unreachable
    assert any('больше 8' in w for w in calculated.warnings)
    assert not any(s==1 for s,_ in calculated.add)
    assert existing[1]<=calculated.links[1]


def test_saturated_group_has_no_partial_write_plan():
    existing={1:set([-11,-12,-13,-14,-15,-16,-17,-18]),
              2:set(),3:set()}
    calculated=plan(existing)
    assert calculated.unreachable
    assert not calculated.add
    assert calculated.remove==()
    assert calculated.warnings


def test_unavoidable_long_routes_reported_not_falsely_marked_three():
    n=13
    existing={i:{(i%n)+1} | set(-j for j in range(1,8)) for i in range(1,n+1)}
    calculated=plan(existing)
    assert calculated.unreachable==0
    assert calculated.diameter==12
    assert not calculated.add
    assert any('12' in w for w in calculated.warnings)


def test_snapshot_must_include_every_selected_book():
    with pytest.raises(ValueError,match='первый проход'):
        build_selected_plan(books(1,2,3),observed={1:{2},2:{3}})


def test_309_books_sparse_graph_is_fast_enough_and_reachable():
    import time
    n=309
    existing={i:set() for i in range(1,n+1)}
    started=time.monotonic()
    calculated=plan(existing)
    assert calculated.unreachable==0 and calculated.diameter <= 3
    assert all(len(v)<=8 for v in calculated.links.values())
    assert time.monotonic()-started<15  # CI machine can be considerably slower


def test_separate_persisted_snapshots_survive_other_group_scans(tmp_path):
    db=NetworkStore(tmp_path/'groups.db')
    try:
        left=[1,2,3]
        right=[3,4,5]
        k1=db.begin_group_scan('rulate',17,left,'first')
        for i in left:
            db.mark_group_scan_row('rulate',17,k1,i,[((i%3)+1)],'first')
            db.mark_snapshot('rulate',17,i,[((i%3)+1)],'first')
        snap1=db.finish_group_scan('rulate',17,left,'first')
        assert len(snap1)==3
        k2=db.begin_group_scan('rulate',17,right,'second')
        for i in right:
            db.mark_group_scan_row('rulate',17,k2,i,[],'second')
            db.mark_snapshot('rulate',17,i,[],'second')
        db.finish_group_scan('rulate',17,right,'second')
        assert db.group_snapshot('rulate',17,left)[1]==snap1
        assert db.group_snapshot('rulate',17,right)[1]=={3:set(),4:set(),5:set()}
        assert db.group_key(left)==db.group_key(reversed(left))
    finally:
        db.close()
    reopened=NetworkStore(tmp_path/'groups.db')
    try:
        assert reopened.group_snapshot('rulate',17,left)[1]==snap1
        assert len(reopened.list_groups('rulate',17))==2
    finally:
        reopened.close()


def test_incomplete_scan_does_not_replace_previously_complete_scan(tmp_path):
    db=NetworkStore(tmp_path/'groups.db')
    try:
        key=db.begin_group_scan('erolate',3,[8,9],'complete1')
        for i in (8,9):
            db.mark_group_scan_row('erolate',3,key,i,[],'complete1')
        db.finish_group_scan('erolate',3,[8,9],'complete1')
        db.begin_group_scan('erolate',3,[8,9],'incomplete2')
        db.mark_group_scan_row('erolate',3,key,8,[9],'incomplete2')
        with pytest.raises(ValueError,match='не все книги'):
            db.finish_group_scan('erolate',3,[8,9],'incomplete2')
        meta,snapshot=db.group_snapshot('erolate',3,[8,9])
        assert meta['scan_id']=='complete1'
        assert snapshot=={8:set(),9:set()}
        db.group_status('erolate',3,[8,9],'scan_failed')
        assert db.group('erolate',3,[8,9])['status']=='scan_failed'
    finally:
        db.close()


def test_group_edge_dependencies_are_union_and_recomputed_not_permanent(tmp_path):
    db=NetworkStore(tmp_path/'groups.db')
    try:
        one=[1,2,3]
        two=[2,3,4]
        for ids,scan in ((one,'scan1'),(two,'scan2')):
            key=db.begin_group_scan('rulate',7,ids,scan)
            for bid in ids:
                db.mark_group_scan_row('rulate',7,key,bid,[],scan)
            db.finish_group_scan('rulate',7,ids,scan)
        for edge in ((1,2),(2,3),(3,1),(3,4),(4,2)):
            db.confirmed_add('rulate',7,*edge)
        db.finish_group('rulate',7,one,'scan1',{(1,2),(2,3),(3,1)})
        db.finish_group('rulate',7,two,'scan2',{(2,3),(3,4),(4,2)})
        assert not db.is_managed('rulate',7,2,3)
        with pytest.raises(ValueError,match='сохранённой сетью'):
            db.confirmed_remove('rulate',7,2,3)
        # Replacing the first group's edge set cannot remove the second's pin.
        db.finish_group('rulate',7,one,'scan1',set())
        assert not db.is_managed('rulate',7,2,3)
        assert db.is_managed('rulate',7,1,2)
        db.finish_group('rulate',7,two,'scan2',set())
        assert db.is_managed('rulate',7,2,3)
    finally:
        db.close()


def test_essential_managed_edges_does_not_pin_redundant_link():
    existing={1:{2,3},2:{1,3},3:{1,2}}
    managed={1:{2,3},2:{1,3},3:{1,2}}
    pins=essential_managed_edges(existing,managed)
    assert 0<len(pins)<6
    graph={s:set(targets) for s,targets in existing.items()}
    for edge in set((s,t) for s in existing for t in existing[s]) - pins:
        graph[edge[0]].discard(edge[1])
    assert distances(graph)[2]==0
    assert distances(graph)[0]<=3


class Recorder:
    def __init__(self):self.values=[]
    def emit(self,*args):self.values.append(args[0] if len(args)==1 else args)


def fake_chrome(monkeypatch,tmp_path):
    monkeypatch.setattr(browser,'get_shared_profile_dir',lambda *a,**k:tmp_path)
    @contextmanager
    def open_browser(*args,**kwargs):
        yield None, object()
    monkeypatch.setattr(browser,'managed_chrome_profile',open_browser)


def scan_group(db, ids, remote, site='rulate', scope=5, scan_id='scan-1'):
    key=db.begin_group_scan(site,scope,ids,scan_id)
    for source in ids:
        db.mark_snapshot(site,scope,source,remote[source],scan_id)
        db.mark_group_scan_row(site,scope,key,source,remote[source],scan_id)
    db.finish_group_scan(site,scope,ids,scan_id)
    return key


def test_pass1_is_read_only_and_persists_group(tmp_path,monkeypatch):
    fake_chrome(monkeypatch,tmp_path)
    remote={1:{2:{}},2:{3:{}},3:{1:{}}}
    added=[]
    monkeypatch.setattr(browser,'_open_connected',lambda p,s,b:dict(remote[b]))
    monkeypatch.setattr(browser,'_add_link',lambda *args:added.append(args))
    db=NetworkStore(tmp_path/'test.db')
    try:
        key=db.begin_group_scan('rulate',5,[1,2,3],'remote1')
        worker=browser.ConnectedScanWorker(site='rulate',scope_id=5,
            account={'id':3},books=books(1,2,3),store=db,
            group_key=key,scan_id='remote1',pause=.5)
        worker._pause=lambda:None
        worker.finished_work=Recorder()
        worker.failed=Recorder()
        worker.scanned=Recorder()
        worker.run()
        assert not worker.failed.values
        assert worker.finished_work.values[0]['count']==3
        db.finish_group_scan('rulate',5,[1,2,3],'remote1')
        assert db.group_snapshot('rulate',5,[1,2,3])[1]=={1:{2},2:{3},3:{1}}
        assert not added and not db.managed('rulate',5)
    finally:db.close()


def test_pass2_only_writes_planned_additions_and_visits_all_books(tmp_path,monkeypatch):
    fake_chrome(monkeypatch,tmp_path)
    remote={1:{2:{}},2:{3:{}},3:{1:{}},4:{1:{}}}
    db=NetworkStore(tmp_path/'test.db')
    try:
        key=scan_group(db,list(remote),remote)
        existing={s:set(edges) for s,edges in remote.items()}
        calculated=plan(existing)
        assert len(calculated.add)==1 and calculated.add[0][1]==4
        db.group_status('rulate',5,list(remote),'applying',scan_id='scan-1')
        checked=[]; submitted=[]
        def read(_page,_site,source):
            checked.append(source)
            return dict(remote[source])
        def add(_page,_site,source,target):
            submitted.append((source,target))
            remote[source][target]={}
            return dict(remote[source])
        monkeypatch.setattr(browser,'_open_connected',read)
        monkeypatch.setattr(browser,'_add_link',add)
        worker=browser.ConnectedSyncWorker(
            site='rulate',scope_id=5,account={'id':3},books=books(1,2,3,4),
            store=db,observed=existing,scan_id='scan-1',group_key=key,
            operations=[('add',s,t) for s,t in calculated.add],
            strict_snapshot=True,internal_only=True,verify_all_sources=True,pause=.5)
        worker._pause=lambda:None
        worker.progress=Recorder();worker.failed=Recorder()
        worker.finished_work=Recorder(); worker.source_checked=Recorder()
        worker.run()
        assert not worker.failed.values
        assert checked==[1,2,3,4]
        assert submitted==list(calculated.add)
        assert len(worker.source_checked.values)==4
        assert worker.finished_work.values[0]['verified_sources']==4
        source,target=calculated.add[0]
        assert target in db.group_snapshot('rulate',5,list(remote))[1][source]
        assert not db.is_managed('rulate',5,source,target)  # pinned while applying
    finally:db.close()


def test_pass2_stale_source_aborts_without_post(tmp_path,monkeypatch):
    fake_chrome(monkeypatch,tmp_path)
    original={1:{2:{}},2:{1:{}}}
    db=NetworkStore(tmp_path/'test.db')
    try:
        key=scan_group(db,list(original),original)
        monkeypatch.setattr(browser,'_open_connected',lambda p,s,b:{9:{}} if b==1 else dict(original[b]))
        posted=[]
        monkeypatch.setattr(browser,'_add_link',lambda *args:posted.append(args))
        worker=browser.ConnectedSyncWorker(
            site='rulate',scope_id=5,account={'id':3},books=books(1,2),
            store=db,observed={1:{2},2:{1}},scan_id='scan-1',group_key=key,
            operations=[('add',1,2)],strict_snapshot=True,
            internal_only=True,verify_all_sources=True,pause=.5)
        worker._pause=lambda:None
        worker.failed=Recorder();worker.finished_work=Recorder()
        worker.run()
        assert worker.failed.values and 'изменились' in worker.failed.values[0]
        assert not posted
        assert not worker.finished_work.values
    finally:db.close()


def test_selected_worker_rejects_remove_or_external_add(tmp_path,monkeypatch):
    fake_chrome(monkeypatch,tmp_path)
    db=NetworkStore(tmp_path/'test.db')
    try:
        for action,target in [('remove',2),('add',500)]:
            worker=browser.ConnectedSyncWorker(
                site='rulate',scope_id=5,account={'id':3},books=books(1,2),
                store=db,observed={1:set(),2:set()},scan_id='run',group_key='group',
                operations=[(action,1,target)],strict_snapshot=True,
                internal_only=True,verify_all_sources=True,pause=.5)
            worker.failed=Recorder()
            worker.run()
            assert worker.failed.values and 'внутренние добавления' in worker.failed.values[0]
    finally:db.close()


def test_ui_one_button_automatically_runs_both_passes_for_selected_books():
    ui_path=Path(__file__).resolve().parents[1]/'src/full_cycle_app/linked_network/ui.py'
    source=ui_path.read_text(encoding='utf-8')
    tree=ast.parse(source)
    funcs={node.name:ast.get_source_segment(source,node) for node in ast.walk(tree)
           if isinstance(node,ast.FunctionDef)}
    assert 'Создать сеть из выделенных книг' in source
    assert 'self.start_btn.clicked.connect(self.start_chosen_or_all)' in source
    assert 'self.start_selected()' in funcs['start_chosen_or_all']
    assert "self._begin_scan(books, mode='selected')" in funcs['start_selected']
    assert 'self._scan_pending_plan = True' in funcs['_scan_finished']
    assert 'auto_apply=self._one_click_selected' in funcs['_thread_finished']
    assert 'QTimer.singleShot(0, self._continue_one_click_selected)' in funcs['_plan_thread_finished']
    assert 'self.apply_selected(auto=True)' in funcs['_continue_one_click_selected']
    assert 'if not auto:' in funcs['apply_selected']
    assert 'verify_all_sources=True' in funcs['apply_selected']
    assert 'self.start_selected_btn' not in source
    assert 'Проход 1 · Считать связи' not in source

def test_partial_first_pass_can_resume_without_rescanning_completed_books(tmp_path):
    filename=tmp_path/'resumable.db'
    db=NetworkStore(filename)
    ids=[10,20,30]
    try:
        key=db.begin_group_scan('rulate',8,ids,'partial-scan')
        db.mark_group_scan_row('rulate',8,key,10,[20],'partial-scan')
        db.mark_group_scan_row('rulate',8,key,20,[30],'partial-scan')
        db.group_status('rulate',8,ids,'scan_failed')
    finally:db.close()
    reopened=NetworkStore(filename)
    try:
        assert reopened.resumable_group_scan('rulate',8,ids)==('partial-scan',{10,20})
        reopened.mark_group_scan_row('rulate',8,key,30,[10],'partial-scan')
        assert reopened.finish_group_scan('rulate',8,ids,'partial-scan')=={
            10:{20},20:{30},30:{10}}
        assert reopened.resumable_group_scan('rulate',8,ids) is None
    finally:reopened.close()
