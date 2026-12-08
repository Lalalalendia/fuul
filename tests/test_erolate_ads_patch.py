"""Erolate-to-Rulate advertising regression: four cards, all chapters and DOM readiness."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock
import sqlite3

import pytest

from full_cycle_app.erolate.core import build_migration_notice, erolate_book_url
from full_cycle_app.erolate.repository import ErolateStore
from full_cycle_app.erolate.tasks import prepare_erolate_ad_tasks
from full_cycle_app.erolate.browser import missing_erolate_notice_links
from full_cycle_app.advertising.fragment import _looks_like_ad_block, _fill_open_editor, _await_source_editor


def test_migration_uses_four_advertising_cards_with_own_link_and_covers():
    books = [
        {"book_id": i, "title": f"Книга {i}",
         "cover_url": f"https://tl.rulate.ru/i/book/{i}/img.jpg"}
        for i in range(100, 109)
    ]
    html, ids = build_migration_notice({"book_id": 105}, books, seed_text="chapter/42")
    assert ids[0] == 105
    assert len(ids) == len(set(ids)) == 4
    assert html.count('<td style="padding:10px;') == 4
    assert html.count('?ref=326') == 8  # cover and title links per card
    assert html.count('<img src=') == 4
    assert 'FULL_CYCLE_EROLATE_MOVE_V1' in html
    for book_id in ids:
        assert erolate_book_url(book_id).replace('&','&amp;') in html
    assert not _looks_like_ad_block(html), "Ordinary Rulate ads must not replace this block"
    # Per-chapter rotation is deterministic, not identical for every chapter.
    html2, ids2 = build_migration_notice({"book_id": 105}, books, seed_text="chapter/43")
    assert ids2[0] == 105
    assert html != html2
    assert build_migration_notice({"book_id":105}, books, seed_text="chapter/42")[1] == ids


def test_four_cards_without_covers_still_link_correctly():
    pool = [{"book_id": i, "title": f"Book {i}"} for i in range(1, 5)]
    html, ids = build_migration_notice({"book_id": 1}, pool)
    assert len(ids) == 4
    assert html.count('<td style=') == 4
    assert '<img src=' not in html


def test_all_chapters_including_paid_and_delayed_and_avoid_duplicates(tmp_path):
    store = ErolateStore(tmp_path / "p.sqlite3")
    link = store.add_link(rulate_account_id=7, erolate_user_id=559)
    store.sync_books(link, [
        {"book_id": 2052, "title": "Книга А"},
        {"book_id": 2100, "title": "Книга Б"},
        {"book_id": 2110, "title": "Книга В"},
        {"book_id": 2120, "title": "Книга Г"},
        {"book_id": 2130, "title": "Книга Д"},
    ])
    for pid, bid in zip(range(10, 15), [2052, 2100, 2110, 2120, 2130]):
        store.set_match(link, pid, bid)
    chapters = [
        {"rulate_chapter_id": k, "chapter_title": f"Глава {k}",
         "chapter_url": f"https://tl.rulate.ru/book/111/{k}",
         "is_paid": int(k == 502), "is_delayed": int(k == 503)}
        for k in (501, 502, 503)
    ]
    projects = Mock()
    projects.list_projects.return_value = [
        {"id": pid, "title_ru": f"Книга {pid}", "cover_url": "https://tl.rulate.ru/i/book/1/a.jpg"}
        for pid in range(10, 15)
    ]
    projects.list_project_ad_chapter_targets.return_value = chapters
    plan = prepare_erolate_ad_tasks(projects, store, link, mode="all_chapters", project_ids={10})
    assert len(plan["tasks"]) == 3
    assert {t["chapter_id"] for t in plan["tasks"]} == {501, 502, 503}
    assert all(len(t["advertised_book_ids"]) == 4 for t in plan["tasks"])
    # Leave a single ambiguous attempt for 502; other chapters must remain schedulable.
    t = next(x for x in plan["tasks"] if x["chapter_id"] == 502)
    store.mark_ad(link_id=link, project_id=10, rulate_chapter_id=502,
                  erolate_book_id=2052, html_hash=t["html_hash"], status="review",
                  advertised_book_ids=t["advertised_book_ids"])
    plan = prepare_erolate_ad_tasks(projects, store, link, mode="all_chapters", project_ids={10})
    assert {t["chapter_id"] for t in plan["tasks"]} == {501, 503}
    # A verified chapter is skipped but other chapters are not blocked.
    t = next(x for x in plan["tasks"] if x["chapter_id"] == 501)
    store.mark_ad(link_id=link, project_id=10, rulate_chapter_id=501,
                  erolate_book_id=2052, html_hash=t["html_hash"], status="done",
                  advertised_book_ids=t["advertised_book_ids"])
    plan = prepare_erolate_ad_tasks(projects, store, link, mode="all_chapters", project_ids={10})
    assert [t["chapter_id"] for t in plan["tasks"]] == [503]
    store.close()


def test_excluded_books_survive_catalog_resync_and_drop_from_pool(tmp_path):
    store = ErolateStore(tmp_path / "projects.sqlite3")
    link = store.add_link(rulate_account_id=7, erolate_user_id=559)
    books = [{"book_id": 12, "title": "A"}, {"book_id": 13, "title": "B"}]
    store.sync_books(link, books)
    store.set_match(link, 1, 12)
    store.set_match(link, 2, 13)
    store.set_book_excluded(link, 12, True)
    store.sync_books(link, books)
    assert [b["book_id"] for b in store.list_books(link)] == [13]
    assert [m["book_id"] for m in store.list_matches(link, active_only=True)] == [13]
    assert [b["book_id"] for b in store.list_books(link, include_excluded=True)] == [12, 13]
    with pytest.raises(ValueError):
        store.set_match(link, 3, 12)
    store.set_book_excluded(link, 12, False)
    assert len(store.list_matches(link, active_only=True)) == 2
    store.close()


def test_old_database_additive_migrations_preserve_history(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(path) as db:
        db.executescript('''
          CREATE TABLE erolate_books(link_id INTEGER, book_id INTEGER, title TEXT, active INTEGER DEFAULT 1,
                                     PRIMARY KEY(link_id,book_id));
          CREATE TABLE erolate_ad_log(link_id INTEGER, project_id INTEGER, rulate_chapter_id INTEGER,
              erolate_book_id INTEGER, html_hash TEXT, status TEXT, action TEXT,
              last_error TEXT, updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
              PRIMARY KEY(link_id,project_id,rulate_chapter_id));
          INSERT INTO erolate_books VALUES (7,12,'Old book',1);
          INSERT INTO erolate_ad_log(link_id,project_id,rulate_chapter_id,erolate_book_id,
              html_hash,status,action,last_error) VALUES (7,1,42,12,'old','done','create','');
        ''')
    store = ErolateStore(path)
    assert store.list_books(7)[0]["book_id"] == 12
    assert store.get_ad_states(7)[1][0]["status"] == "done"
    assert store.get_ad_states(7)[1][0]["advertised_book_ids"] == []
    store.mark_ad(link_id=7, project_id=1, rulate_chapter_id=42,
                  erolate_book_id=12, html_hash='new', status='done', advertised_book_ids=[12,13,14,15])
    store.mark_ad(link_id=7, project_id=1, rulate_chapter_id=42,
                  erolate_book_id=12, html_hash='new', status='review')
    assert store.get_ad_states(7)[1][0]["advertised_book_ids"] == [12,13,14,15]
    store.close()


def test_verified_html_requires_all_four_links():
    ids = [12,13,14,15]
    html = '<div>' + ''.join(erolate_book_url(x).replace('&', '&amp;') for x in ids) + '</div>'
    assert missing_erolate_notice_links(html, ids) == []
    assert missing_erolate_notice_links(html, [12,13,14,15,16]) == [16]


def test_ui_contains_right_click_hide_restore_and_all_chapters():
    src = (Path(__file__).resolve().parents[1]/'src/full_cycle_app/erolate/ui.py').read_text()
    assert 'self.right.customContextMenuRequested.connect(self._erolate_context_menu)' in src
    assert 'self.ledger.set_book_excluded' in src
    assert 'self.chapter_mode.addItem("Во все главы", "all_chapters")' in src


def test_late_source_toolbar_and_source_mode_already_open_in_chromium():
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        pytest.skip("Playwright unavailable")
    with sync_playwright() as pw:
        try:
            browser = pw.chromium.launch(headless=True, executable_path='/usr/bin/chromium', args=['--no-sandbox'])
        except Exception as exc:
            pytest.skip(f"Chromium unavailable: {exc}")
        page = browser.new_page()
        page.set_content('''<body><button id="edit">Edit</button><div id="editor"></div>
           <input type="button" id="sendTranslate" value="Save" style="display:none">
           <script>
             let saved='';
             document.querySelector('#edit').onclick=()=>setTimeout(()=>{
               let b=document.createElement('a');b.className='cke_button__source';b.textContent='Источник';
               b.href='#';b.onclick=(e)=>{e.preventDefault();b.remove();
                 let ta=document.createElement('textarea');ta.className='cke_source';
                 document.querySelector('#editor').appendChild(ta);
                 document.querySelector('#sendTranslate').style.display='block';};
               document.querySelector('#editor').appendChild(b);
             },700);
             document.querySelector('#sendTranslate').onclick=()=>{
               saved=document.querySelector('textarea.cke_source').value;
               document.querySelector('textarea.cke_source').style.display='none';
               document.querySelector('#sendTranslate').style.display='none';
               window.savedHtml=saved;
             };
           </script></body>''')
        page.locator('#edit').click()
        html = '<table><tr><td>TEST</td></tr></table>'
        _fill_open_editor(page, html)
        assert page.evaluate('window.savedHtml') == html
        # Already-open source mode: must never toggle button again.
        page.evaluate("""() => { const ta=document.querySelector('textarea.cke_source');ta.style.display='block';
          document.querySelector('#sendTranslate').style.display='block'; }""")
        _fill_open_editor(page, 'SECOND')
        assert page.evaluate('window.savedHtml') == 'SECOND'
        browser.close()
