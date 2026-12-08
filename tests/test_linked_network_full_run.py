"""Full-network one-click run and separately bounded test batches."""
from __future__ import annotations

import ast
from contextlib import contextmanager
from pathlib import Path

from full_cycle_app.linked_network import browser
from full_cycle_app.linked_network.core import build_plan, select_run_operations
from full_cycle_app.linked_network.repository import NetworkStore


def _books(n):
    return [{'book_id':i,'title':f'Книга {i}'} for i in range(1,n+1)]


def test_one_click_picks_entire_plan_not_five_links():
    books=_books(200)
    plan=build_plan(books, observed={book['book_id']:set() for book in books})
    operations=[('add',source,target) for source,target in plan.add]
    assert len(operations)==1200
    full=select_run_operations(operations, all_books=True, batch_size=5)
    assert len(full)==1200
    assert len({source for _,source,_ in full})==200
    assert full==operations
    assert select_run_operations(operations, all_books=False, batch_size=5)==operations[:5]
    assert len(select_run_operations(operations, all_books=False, batch_size=99999))==1200


def test_ui_main_button_runs_all_and_test_button_remains_bounded():
    src=(Path(__file__).resolve().parents[1]/'src/full_cycle_app/linked_network/ui.py').read_text(encoding='utf-8')
    tree=ast.parse(src)
    methods={node.name:ast.get_source_segment(src,node) for node in ast.walk(tree)
             if isinstance(node,ast.FunctionDef)}
    assert 'Запустить всю сеть в Chrome' in src
    assert 'Тестовая пачка' in src
    assert 'self.apply_batch(all_books=True)' in methods['start_direct']
    assert 'select_run_operations' in methods['apply_batch']
    assert 'all_books=all_books' in methods['apply_batch']
    assert 'self._worker.start()' in methods['apply_batch']
    assert "self.stop_btn.clicked.connect(self.stop_worker)" in src


def test_worker_can_do_many_books_in_single_visible_chrome_with_progress_and_recovery(tmp_path,monkeypatch):
    books=_books(16)
    plan=build_plan(books, observed={book['book_id']:set() for book in books})
    ops=select_run_operations([('add',s,t) for s,t in plan.add],all_books=True,batch_size=5)
    calls=[]
    remote={b['book_id']:{} for b in books}
    monkeypatch.setattr(browser,'get_shared_profile_dir',lambda aid,login=None:tmp_path)

    @contextmanager
    def visible_chrome(*args,**kwargs):
        calls.append(('chrome_start',args,kwargs))
        yield None,object()
        calls.append(('chrome_end',))
    monkeypatch.setattr(browser,'managed_chrome_profile',visible_chrome)

    def read(_page,_site,source):
        calls.append(('read',source))
        return dict(remote[source])
    def add(_page,_site,source,target):
        calls.append(('add',source,target))
        remote[source][target]={'row_index':len(remote[source])}
        return dict(remote[source])
    monkeypatch.setattr(browser,'_open_connected',read)
    monkeypatch.setattr(browser,'_add_link',add)

    ledger=NetworkStore(tmp_path/'network.sqlite3')
    try:
        worker=browser.ConnectedSyncWorker(
            site='erolate',scope_id=559,account={'id':3,'login':'Aliana_Basil'},
            books=books,store=ledger,operations=ops,observed={},
            scan_id='test-full',strict_snapshot=False,pause=0)
        worker._pause=lambda: None
        done=[]
        class Progress:
            def emit(self,payload):done.append(payload)
        worker.progress=Progress()
        worker.run()
        assert len(done)==len(ops)
        assert done[-1]['done']==len(ops)
        assert done[-1]['total']==len(ops)
        assert len([c for c in calls if c[0]=='chrome_start'])==1
        assert len([c for c in calls if c[0]=='chrome_end'])==1
        assert len({c[1] for c in calls if c[0]=='read'})==len(books)
        assert len([c for c in calls if c[0]=='add'])==len(ops)
        # After a restart, a new full plan can be safely replayed. A remote
        # check sees the links and no extra POST is sent.
        calls.clear()
        again=browser.ConnectedSyncWorker(
            site='erolate',scope_id=559,account={'id':3,'login':'Aliana_Basil'},
            books=books,store=ledger,operations=ops,observed={},
            scan_id='test-full-second',strict_snapshot=False,pause=0)
        again._pause=lambda: None
        again.run()
        assert not [c for c in calls if c[0]=='add']
        assert len([c for c in calls if c[0]=='chrome_start'])==1
    finally:
        ledger.close()


def test_stop_then_resume_full_run_does_not_resubmit_confirmed_links(tmp_path, monkeypatch):
    books=_books(10)
    plan=build_plan(books, observed={book['book_id']:set() for book in books})
    operations=[('add',s,t) for s,t in plan.add]
    remote={b['book_id']:{} for b in books}
    submitted=[]
    monkeypatch.setattr(browser,'get_shared_profile_dir',lambda aid,login=None:tmp_path)

    @contextmanager
    def visible_chrome(*args,**kwargs):
        yield None,object()
    monkeypatch.setattr(browser,'managed_chrome_profile',visible_chrome)
    monkeypatch.setattr(browser,'_open_connected',lambda p,site,source:dict(remote[source]))

    def add(_page,_site,source,target):
        submitted.append((source,target))
        remote[source][target]={'row_index':len(remote[source])}
        return dict(remote[source])
    monkeypatch.setattr(browser,'_add_link',add)

    class StopAfterThree:
        def __init__(self, worker): self.worker=worker;self.events=[]
        def emit(self,payload):
            self.events.append(payload)
            if len(self.events)==3:self.worker.stop()

    store=NetworkStore(tmp_path/'resume.sqlite3')
    try:
        kwargs=dict(site='rulate',scope_id=3,account={'id':3,'login':'test'},
                    books=books,store=store,operations=operations,observed={},
                    strict_snapshot=False,pause=0)
        first=browser.ConnectedSyncWorker(**kwargs,scan_id='pass-1')
        first.progress=StopAfterThree(first)
        first._pause=lambda: None
        first.run()
        assert len(submitted)==3
        assert len(first.progress.events)==3
        assert sum(map(len,store.managed('rulate',3).values()))==3
        resumed=browser.ConnectedSyncWorker(**kwargs,scan_id='pass-2')
        resumed._pause=lambda:None
        resumed.run()
        assert len(submitted)==len(operations)
        assert len(set(submitted))==len(operations)
        assert sum(map(len,store.managed('rulate',3).values()))==len(operations)
    finally:
        store.close()
