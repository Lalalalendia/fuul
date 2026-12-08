"""Directed Rulate/Erolate related-book network: safety and graph guarantees."""
from __future__ import annotations

import ast
from pathlib import Path
import pytest

from full_cycle_app.linked_network.core import (
    book_url,parse_book_id,debruijn_links,distances,build_plan,
)
from full_cycle_app.linked_network.browser import parse_connected_payload, ConnectedError
from full_cycle_app.linked_network.repository import NetworkStore


def _books(n):
    return [{'book_id':i,'title':f'Книга {i}'} for i in range(1,n+1)]


def _empty(n):
    return {i:set() for i in range(1,n+1)}


def test_fixed_schemes_and_identifiers():
    assert book_url('erolate',2130,connected=True)=='https://erolate.org/book/2130/connected'
    assert book_url('rulate',114,connected=True)=='https://tl.rulate.ru/book/114/connected'
    for site in ('rulate','erolate'):
        assert parse_book_id(site,book_url(site,123))==123
        assert parse_book_id(site,book_url(site,123,connected=True)+'?delete=100')==123
        assert parse_book_id(site,'https://evil.example/book/123/connected')==0
        assert parse_book_id(site,'https://'+('tl.rulate.ru' if site=='erolate' else 'erolate.org')+'/book/123')==0


@pytest.mark.parametrize('n,k,diam',[(1,6,0),(7,6,1),(36,6,2),(200,6,3),(245,7,3),(512,8,3)])
def test_debruijn_diameter_and_degree(n,k,diam):
    graph=debruijn_links(range(1,n+1),degree=k)
    assert distances(graph)[0]==diam
    assert all(s not in targets and len(targets)<=k for s,targets in graph.items())


def test_initial_plan_200_books_six_links_and_1200_changes():
    plan=build_plan(_books(200),observed=_empty(200))
    assert (len(plan.add),len(plan.remove),plan.diameter,plan.unreachable)==(1200,0,3,0)
    assert all(len(row)==6 for row in plan.links.values())


def test_245_books_expand_to_seven_links_maintain_three_hops():
    plan=build_plan(_books(245),observed=_empty(245))
    assert plan.diameter==3
    assert max(map(len,plan.links.values()))==7


def test_preserves_manual_links_and_never_removes_unknown():
    observed=_empty(200)
    observed[1]={150,151}
    plan=build_plan(_books(200),observed=observed,managed={})
    assert {150,151} <= plan.links[1]
    assert not plan.remove
    assert len(plan.links[1])<=8


def test_only_managed_edges_can_be_removed():
    base=debruijn_links(range(1,201))
    observed={s:set(targets) for s,targets in base.items()}
    original=next(iter(observed[1]))
    observed[1].add(5000)  # outside network, pinned
    # Change membership, so some of the previously managed edges may be retired.
    plan=build_plan(_books(200),observed=observed,
                    managed={1:set(base[1])},prefer_incremental=False,max_links=8)
    assert 5000 in plan.links[1]
    assert all((s,t)!=(1,5000) for s,t in plan.remove)
    assert original in plan.links[1] or (1,original) in plan.remove


def test_cloning_adds_201st_book_without_rewriting_old_links():
    old=debruijn_links(range(1,201))
    observed={**old,201:set()}
    plan=build_plan(_books(201),observed=observed,managed=old,
                    previous_members=range(1,201))
    assert plan.strategy=='incremental'
    assert plan.diameter==3
    assert plan.remove==()
    assert all(len(targets)<=8 for targets in plan.links.values())
    assert all(old[s] <= plan.links[s] for s in old)


def test_incremental_is_not_guessed_from_partially_completed_initial_batch():
    old=debruijn_links(range(1,201))
    plan=build_plan(_books(201),observed={**old,201:set()},managed=old)
    assert plan.strategy=='generalized-de-bruijn'


def test_rejects_incomplete_and_overlimit_site_snapshots():
    with pytest.raises(ValueError,match='полностью'):
        build_plan(_books(3),observed={1:set(),2:set()})
    with pytest.raises(ValueError,match='уже 9'):
        build_plan(_books(10),observed={**_empty(10),1:set(range(100,109))})


def test_parse_site_connection_form_add_and_delete_ids_are_different():
    data={
      'form_ready':True,'form_action':'/book/2130/connected',
      'rows':[{'row_index':0,'href':'/book/2052/','title':'Соседняя книга',
               'delete_action':'/book/2130/connected?delete=114','delete_id':'114'}],
    }
    parsed=parse_connected_payload('erolate',2130,data)
    assert set(parsed)=={2052}
    assert parsed[2052]['delete_id']=='114'
    assert parsed[2052]['delete_action'].endswith('delete=114')
    data['rows'][0]['delete_id']='2052'  # malicious/mismatched form field
    assert parse_connected_payload('erolate',2130,data)[2052]['delete_id']==''
    data['form_action']='/book/999/connected'
    with pytest.raises(ConnectedError,match='другой книге'):
        parse_connected_payload('erolate',2130,data)


def test_ledger_is_per_site_scope_and_requires_complete_fresh_scan(tmp_path):
    repo=NetworkStore(tmp_path/'projects.sqlite3')
    try:
        repo.mark_snapshot('erolate',5,2130,[2052,1001],'run1')
        repo.mark_snapshot('erolate',5,2052,[],'run1')
        assert repo.verified_snapshot('erolate',5,[2130,2052],'run1')=={2130:{2052,1001},2052:set()}
        with pytest.raises(ValueError):
            repo.verified_snapshot('rulate',5,[2130,2052],'run1')
        with pytest.raises(ValueError):
            repo.verified_snapshot('erolate',6,[2130,2052],'run1')
        repo.confirmed_add('erolate',5,2130,2052)
        assert repo.is_managed('erolate',5,2130,2052)
        assert not repo.is_managed('rulate',5,2130,2052)
        repo.confirmed_remove('erolate',5,2130,2052)
        assert not repo.is_managed('erolate',5,2130,2052)
        repo.set_members('erolate',5,[2130,2052])
        assert repo.members('erolate',5)=={2130,2052}
        assert len(repo.recent('erolate',5))==2
    finally:
        repo.close()


def test_ledger_is_persistent_across_process_reopen(tmp_path):
    filename=tmp_path/'data.sqlite3'
    one=NetworkStore(filename)
    one.confirmed_add('rulate',12,15,18)
    one.close()
    two=NetworkStore(filename)
    try: assert two.managed('rulate',12)=={15:{18}}
    finally: two.close()


def test_ui_shell_integrates_lazily_without_extra_auth():
    root=Path(__file__).resolve().parents[1]/'src/full_cycle_app'
    source=(root/'ui/main_window/shell.py').read_text(encoding='utf-8')
    ast.parse(source)
    assert '"Сеть переводов"' in source
    assert 'ConnectedNetworkTab' in source
    ui=(root/'linked_network/ui.py').read_text(encoding='utf-8')
    assert 'get_shared_profile_dir' not in ui  # Worker exclusively reuses Rulate profiles
    assert 'self.erolate.list_books(int(self.scope.currentData()))' in ui

@pytest.mark.parametrize('site',['erolate','rulate'])
def test_real_chromium_form_add_remove_and_verify(site, monkeypatch):
    """Test actual DOM selectors with a local form. No remote site requests."""
    import shutil
    from playwright.sync_api import sync_playwright
    from full_cycle_app.linked_network import browser as connected
    executable=shutil.which('chromium')
    if not executable: pytest.skip('System Chromium not installed')
    source=2130
    markup=f'''<!DOCTYPE html><html><body><h2>Связанные переводы</h2>
        <form id="form-edit" action="/book/{source}/connected" method="post">
        <select name="site"><option value="other">Другой сайт</option>
        <option value="current">Текущий сайт</option></select>
        <input type="text" name="BookConnected[connected_id]" id="BookConnected_connected_id">
        <button type="submit">Сохранить</button></form>
        <div class="for_table_container"><table><tbody>
        <tr><td><a href="/book/2052/">Книга 2052</a></td><td>
        <form method="post" action="/book/{source}/connected?delete=114">
        <input type="hidden" name="delete" value="114"><button type="submit">Убрать</button></form>
        </td></tr></tbody></table></div>
        <script>
        let nextId=115;
        document.addEventListener('submit', event => {{
          event.preventDefault();
          const form=event.target;
          if (form.id === 'form-edit') {{
            const book=Number(form.querySelector('input[name="BookConnected[connected_id]"]').value);
            if (form.querySelector('select').value !== 'current') return;
            const id=nextId++;
            const row=document.createElement('tr');
            row.innerHTML=`<td><a href="/book/${{book}}/">Книга ${{book}}</a></td>
                <td><form method="post" action="/book/{source}/connected?delete=${{id}}">
                <input type="hidden" name="delete" value="${{id}}">
                <button type="submit">Убрать</button></form></td>`;
            document.querySelector('.for_table_container tbody').appendChild(row);
          }} else if (form.matches('form[action*="connected?delete="]')) {{
            form.closest('tr').remove();
          }}
        }});
        </script></body></html>'''
    with sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True,executable_path=executable,args=['--no-sandbox'])
        try:
            page=browser.new_page()
            page.set_content(markup)
            monkeypatch.setattr(connected,'_open_connected',lambda p,s,b:connected.read_connections(p,s,b))
            existing=connected.read_connections(page,site,source)
            assert set(existing)=={2052}
            assert existing[2052]['delete_id']=='114'
            after=connected._add_link(page,site,source,2200)
            assert set(after)=={2052,2200}
            assert page.locator('form#form-edit select').input_value()=='current'
            after2=connected._remove_link(page,site,source,2052,after[2052])
            assert set(after2)=={2200}
        finally:
            browser.close()


def test_cross_site_links_are_pinned_and_count_capacity(tmp_path):
    from full_cycle_app.linked_network.browser import parse_connected_payload
    payload={'form_ready':True,'form_action':'/book/2130/connected','rows':[
      {'href':'https://tl.rulate.ru/book/500/','row_index':0,'delete_id':'42',
       'delete_action':'/book/2130/connected?delete=42','title':'Другой сайт'}]}
    parsed=parse_connected_payload('erolate',2130,payload)
    assert set(parsed)=={-500}
    store=NetworkStore(tmp_path/'db.sqlite3')
    store.mark_snapshot('erolate',7,2130,parsed,'scan-a')
    got=store.verified_snapshot('erolate',7,[2130],'scan-a')
    assert got[2130]=={-500}
    store.close()
    books=_books(7)
    observed=_empty(7)
    observed[1].add(-500)
    plan=build_plan(books,observed=observed)
    assert -500 in plan.links[1]
    assert (1,-500) not in plan.remove
    assert len(plan.links[1])<=8


def test_reject_protocol_relative_cross_host():
    assert parse_book_id('erolate','//attacker.example/book/2052/') == 0
    assert parse_book_id('erolate','http://erolate.org/book/2052/') == 0


def test_sync_never_deletes_unmanaged_link_even_with_approved_task(tmp_path,monkeypatch):
    import contextlib
    from full_cycle_app.linked_network import browser
    store=NetworkStore(tmp_path/'db.sqlite3')
    store.mark_snapshot('erolate',5,2130,[2052],'run1')
    monkeypatch.setattr(browser,'get_shared_profile_dir',lambda *a,**k:tmp_path)
    @contextlib.contextmanager
    def fake_browser(*a,**k): yield (None,object())
    monkeypatch.setattr(browser,'managed_chrome_profile',fake_browser)
    monkeypatch.setattr(browser,'_open_connected',lambda *a,**k:{2052:{'delete_id':'114'}})
    calls=[]
    monkeypatch.setattr(browser,'_remove_link',lambda *a,**k:calls.append('deleted'))
    worker=browser.ConnectedSyncWorker(site='erolate',scope_id=5,
        account={'id':3,'login':'test'},books=_books(3),store=store,
        operations=[('remove',2130,2052)],observed={2130:{2052}},scan_id='run1')
    worker.run()
    assert calls==[]
    assert store.managed('erolate',5)=={}
    assert store.recent('erolate',5)[0]['event']=='review'
    store.close()


def test_ambiguous_add_does_not_mark_managed_or_silently_retry(tmp_path,monkeypatch):
    import contextlib
    from full_cycle_app.linked_network import browser
    store=NetworkStore(tmp_path/'db.sqlite3')
    store.mark_snapshot('rulate',3,100,[],'run2')
    monkeypatch.setattr(browser,'get_shared_profile_dir',lambda *a,**k:tmp_path)
    @contextlib.contextmanager
    def fake_browser(*a,**k): yield (None,object())
    monkeypatch.setattr(browser,'managed_chrome_profile',fake_browser)
    monkeypatch.setattr(browser,'_open_connected',lambda *a,**k:{})
    attempts=[]
    def failed_after_click(*a,**k):
        attempts.append(1)
        raise browser.ConnectedError('Неизвестно, принял ли сайт запись')
    monkeypatch.setattr(browser,'_add_link',failed_after_click)
    worker=browser.ConnectedSyncWorker(site='rulate',scope_id=3,
        account={'id':3,'login':'test'},books=_books(3),store=store,
        operations=[('add',100,101),('add',100,102)],observed={100:set()},scan_id='run2')
    worker.run()
    assert attempts==[1]
    assert store.managed('rulate',3)=={}
    assert store.verified_snapshot('rulate',3,[100],'run2')=={100:set()}
    store.close()
