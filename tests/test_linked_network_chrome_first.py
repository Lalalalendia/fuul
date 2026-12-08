"""The related-translations workflow starts browser edits in one click."""
from __future__ import annotations

import ast
from contextlib import contextmanager
from pathlib import Path

from full_cycle_app.linked_network import browser
from full_cycle_app.linked_network.repository import NetworkStore


class Signal:
    def __init__(self, callback):
        self.callback = callback
    def emit(self, value):
        self.callback(value)


def _worker(tmp_path, monkeypatch, *, source=2130, target=2052):
    seen = []
    monkeypatch.setattr(browser, 'get_shared_profile_dir', lambda aid, login=None: tmp_path)
    @contextmanager
    def visible_chrome(profile, account, **kwargs):
        seen.append(('chrome', profile, account, kwargs))
        yield None, object()
    monkeypatch.setattr(browser, 'managed_chrome_profile', visible_chrome)
    store=NetworkStore(tmp_path/'network.sqlite3')
    worker=browser.ConnectedSyncWorker(
        site='erolate', scope_id=559,
        account={'id':3,'login':'Aliana_Basil'},
        books=[{'book_id':source,'title':'Book'}],
        store=store, operations=[('add',source,target)],
        observed={}, scan_id='one-click', strict_snapshot=False, pause=0,
    )
    return worker, store, seen


def test_real_visible_chrome_and_same_rulate_account_profile(tmp_path,monkeypatch):
    worker,store,seen=_worker(tmp_path,monkeypatch)
    monkeypatch.setattr(browser,'_open_connected',lambda p,s,b:{})
    monkeypatch.setattr(browser,'_add_link',lambda p,s,b,t:{t:{'row_index':0}})
    try:
        worker.run()
        assert seen==[('chrome',tmp_path,3,{'headless':False,'background_window':False})]
        assert store.managed('erolate',559)=={2130:{2052}}
    finally:
        store.close()


def test_403_keeps_chrome_open_for_manual_login_then_writes(tmp_path,monkeypatch):
    worker,store,seen=_worker(tmp_path,monkeypatch)
    actions=[]
    def first_read(page,site,source):
        actions.append('navigate')
        raise browser.ConnectedAccessError('HTTP 403')
    monkeypatch.setattr(browser,'_open_connected',first_read)
    def check_visible(page,site,response,source):
        assert response is None
        actions.append('verify_visible_tab')
    monkeypatch.setattr(browser,'_check_url_and_response',check_visible)
    monkeypatch.setattr(browser,'read_connections',lambda page,site,source: actions.append('read_form') or {})
    monkeypatch.setattr(browser,'_add_link',lambda p,s,b,t:actions.append('save') or {t:{'row_index':0}})
    messages=[]
    def on_access(message):
        messages.append(message)
        worker.continue_after_manual_login(True)
    worker.manual_access_needed=Signal(on_access)
    try:
        worker.run()
        assert actions==['navigate','verify_visible_tab','read_form','save']
        assert 'Chrome открыт' in messages[0]
        assert store.managed('erolate',559)=={2130:{2052}}
    finally:
        store.close()


def test_cancel_manual_403_does_not_submit(tmp_path,monkeypatch):
    worker,store,seen=_worker(tmp_path,monkeypatch)
    monkeypatch.setattr(browser,'_open_connected',lambda *a:(_ for _ in ()).throw(browser.ConnectedAccessError('HTTP 403')))
    attempts=[]
    monkeypatch.setattr(browser,'_add_link',lambda *a:attempts.append(True))
    worker.manual_access_needed=Signal(lambda msg:worker.continue_after_manual_login(False))
    try:
        worker.run()
        assert attempts==[]
        assert store.managed('erolate',559)=={}
    finally:
        store.close()


def test_visible_chrome_moves_tab_to_foreground():
    class Page:
        url='https://erolate.org/book/2130/connected'
        def __init__(self):self.calls=[]
        def bring_to_front(self):self.calls.append('front')
        def goto(self,url,**kwargs):
            self.calls.append(('goto',url))
            return None
    page=Page()
    saved=browser.read_connections
    browser.read_connections=lambda p,s,b:{}
    try:
        result=browser._open_connected(page,'erolate',2130)
        assert result=={}
        assert page.calls==['front',('goto','https://erolate.org/book/2130/connected')]
    finally:
        browser.read_connections=saved


def test_single_click_start_does_not_run_probes_or_extra_confirmations():
    path=Path(__file__).resolve().parents[1]/'src/full_cycle_app/linked_network/ui.py'
    source=path.read_text(encoding='utf-8')
    ast.parse(source)
    assert 'Запустить всю сеть в Chrome' in source
    assert 'self.start_btn.clicked.connect(self.start_chosen_or_all)' in source
    tree=ast.parse(source)
    methods={node.name:ast.get_source_segment(source,node) for node in ast.walk(tree)
             if isinstance(node,ast.FunctionDef)}
    assert 'self.start_selected()' in methods['start_chosen_or_all']
    assert 'self.start_direct()' in methods['start_chosen_or_all']
    assert 'self.calculate(auto_apply=True)' in methods['start_direct']
    assert 'self._auto_apply_token' in methods['_plan_thread_finished']
    assert 'self.apply_batch(all_books=True)' in methods['start_direct']
    assert 'start_probe' not in methods['start_direct']
    assert 'start_scan' not in methods['start_direct']
    assert 'QMessageBox.question' not in methods['start_direct']
    assert 'if any(action == \'remove\'' in methods['apply_batch']
    assert 'self._worker.manual_access_needed.connect(self._manual_access_needed)' in source


def test_login_redirect_keeps_visible_chrome_available_for_manual_recovery():
    class Response: status=200
    class Page:
        url='https://erolate.org/login'
        def bring_to_front(self): pass
        def goto(self,*a,**kw):return Response()
    try:
        browser._open_connected(Page(),'erolate',2130)
        assert False, 'A login redirect must require manual completion'
    except browser.ConnectedAccessError as exc:
        assert 'Возможно, требуется вход' in str(exc)


def test_no_editor_form_does_not_result_in_blind_post():
    class Page:
        url='https://erolate.org/book/2130/connected'
        def bring_to_front(self):pass
        def goto(self,*a,**kw):return None
        def locator(self,*a,**kw):return self
        def wait_for(self,*a,**kw):raise TimeoutError('Form not loaded')
    try:
        browser._open_connected(Page(),'erolate',2130)
        assert False, 'An unavailable form must fail before POST'
    except browser.ConnectedAccessError as exc:
        assert 'форма добавления связи не появилась' in str(exc)
