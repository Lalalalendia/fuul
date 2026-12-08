from __future__ import annotations

from full_cycle_app.sources.cleanup import clean_101kks_source_text, clean_source_text_for_source
from full_cycle_app.sources.parsers.http_transport import parse_chapter_html
from full_cycle_app.sources.parsers.site_profiles import get_site_parser_profile
from full_cycle_app.storage.store import ProjectStore


DIRTY = """2025-08-12 20:13:28
作者：佚名
藍雨
麻豆
小玲
安亭
零八
小妖
考拉
小軍
秋木
此時，因為前方排隊買煎餅的人數太多，所以，排隊中的江淼掏出了手機，等待時間，給自己解悶。
他玩了一會兒消消樂，抬頭就看到前方那個昏昏欲睡的GG海報上的一等獎。
"""

CLEAN = """此時，因為前方排隊買煎餅的人數太多，所以，排隊中的江淼掏出了手機，等待時間，給自己解悶。
他玩了一會兒消消樂，抬頭就看到前方那個昏昏欲睡的GG海報上的一等獎。"""


def test_101kks_cleanup_removes_timestamp_author_and_tag_bar():
    assert clean_101kks_source_text(DIRTY) == CLEAN


def test_101kks_cleanup_supports_timestamp_and_author_on_one_line():
    text = "2026-08-22 00:41:46 作者：佚名\n藍雨\n麻豆\n真正正文第一句。"
    assert clean_101kks_source_text(text) == "真正正文第一句。"


def test_source_cleanup_is_scoped_to_101kks_only():
    assert clean_source_text_for_source("https://example.com/txt/1", DIRTY) == DIRTY
    assert clean_source_text_for_source("https://101kks.com/txt/1", DIRTY) == CLEAN


def test_101kks_builtin_profile_owns_site_boilerplate_selectors():
    profile = get_site_parser_profile("101kks.com")
    assert profile is not None
    assert ".hide720.txtinfo" in profile.chapter_remove_css
    assert ".chase-book-btn" in profile.chapter_remove_css


def test_http_parser_drops_101kks_dom_metadata_and_tags():
    html = """
    <html><body>
      <div id="txtcontent">
        <div class="hide720 txtinfo"><span>2026-08-22 00:41:46</span><span>作者：佚名</span></div>
        <div class="chase-book-btn"><a>藍雨</a><a>麻豆</a><a>小玲</a></div>
        <p>真正正文第一句，這一行足夠長以通過最小長度檢查。</p><p>真正正文第二句，這裡仍然是小說正文。</p>
      </div>
    </body></html>
    """
    parsed = parse_chapter_html(
        html,
        title="第2章",
        url="https://101kks.com/txt/17941/8141078.html",
        selectors={
            "content_css": ["#txtcontent"],
            "remove_css": [".hide720.txtinfo", ".chase-book-btn"],
            "min_text_len": 10,
        },
    )
    assert parsed["text"] == "真正正文第一句，這一行足夠長以通過最小長度檢查。\n真正正文第二句，這裡仍然是小說正文。"


def test_project_store_migrates_existing_101kks_source_text_once(tmp_path):
    db_path = tmp_path / "projects.sqlite3"
    store = ProjectStore(db_path)
    try:
        with store._lock:
            project = store._conn.execute(
                "INSERT INTO projects(rulate_book_id, rulate_url, title_ru) VALUES (1, 'https://tl.rulate.ru/book/1', 'Book')"
            )
            project_id = int(project.lastrowid)
            source = store._conn.execute(
                """
                INSERT INTO project_sources(project_id, source_book_id, source_url, domain, external_book_id)
                VALUES (?, 17941, 'https://101kks.com/book/17941.html', '101kks.com', '17941')
                """,
                (project_id,),
            )
            source_id = int(source.lastrowid)
            store._conn.execute(
                """
                INSERT INTO source_chapters(
                    project_source_id, chapter_index, chapter_title, chapter_url, source_text, text_len,
                    translated_text, translated_text_len, translation_status
                ) VALUES (?, 2, '第2章', 'https://101kks.com/txt/17941/8141078.html', ?, ?, 'Перевод', 7, 'translated')
                """,
                (source_id, DIRTY, len(DIRTY)),
            )
            store._conn.execute(
                "DELETE FROM app_data_migrations WHERE migration_key = '20260822_101kks_source_boilerplate_v1'"
            )
            store._conn.commit()

        assert store.cleanup_101kks_source_boilerplate() == 1
        row = store.get_source_chapter(source_id, 2)
        assert row is not None
        assert row["source_text"] == CLEAN
        assert row["text_len"] == len(CLEAN)
        assert row["translation_status"] == "stale"
        assert store.cleanup_101kks_source_boilerplate() == 0
    finally:
        store.close()


def test_new_101kks_chapter_is_cleaned_before_storage(tmp_path):
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        with store._lock:
            project = store._conn.execute(
                "INSERT INTO projects(rulate_book_id, rulate_url, title_ru) VALUES (2, 'https://tl.rulate.ru/book/2', 'Book')"
            )
            project_id = int(project.lastrowid)
            source = store._conn.execute(
                """
                INSERT INTO project_sources(project_id, source_book_id, source_url, domain, external_book_id)
                VALUES (?, 17941, 'https://101kks.com/book/17941.html', '101kks.com', '17941')
                """,
                (project_id,),
            )
            source_id = int(source.lastrowid)
            store._conn.commit()

        assert store.save_source_chapters(
            project_source_id=source_id,
            chapters=[{
                "chapter_index": 2,
                "chapter_title": "第2章",
                "chapter_url": "https://101kks.com/txt/17941/8141078.html",
                "source_text": DIRTY,
                "parse_status": "saved",
            }],
        ) == 1
        row = store.get_source_chapter(source_id, 2)
        assert row is not None
        assert row["source_text"] == CLEAN
    finally:
        store.close()


def test_101kks_uses_toc_first_flow():
    from full_cycle_app.sources.parsers.site_runtime import get_site_runtime

    site = get_site_runtime("101kks.com")
    assert site.toc_first is True
    assert site.toc_can_supply_metadata is True
    assert site.catalog_transport_order() == ("HTTP_DIRECT", "BROWSER_FETCH", "BROWSER_NAV")
    assert site.toc_url(8011) == "https://101kks.com/ajax_novels/chapterlist/8011.html"


