from full_cycle_app.sources.parsers.site_compat import build_101kks_toc_url, get_101kks_site_config


def test_101kks_uses_current_ajax_toc_endpoint():
    # Проверяет актуальный endpoint полного каталога 101kks без изменения legacy donor worker.
    assert build_101kks_toc_url("101kks.com", 8011) == "https://101kks.com/ajax_novels/chapterlist/8011.html"


def test_101kks_toc_uses_all_anchor_links_without_legacy_loadmore():
    # Проверяет site-specific TOC contract 101kks поверх неизменённого legacy scanner.
    config = get_101kks_site_config("101kks.com")

    assert config is not None
    assert config["toc_wait_css"] == ["a[href]"]
    assert config["toc_selectors"] == ["a[href]"]
    assert config["has_loadmore"] is False


def test_other_sites_keep_legacy_paths():
    # Проверяет, что compatibility helper не вмешивается в остальные donor-сайты.
    assert build_101kks_toc_url("www.69shuba.com", 123) is None
    assert get_101kks_site_config("www.69shuba.com") is None


def test_find_book_by_source_www_candidate_matching(tmp_path):
    from full_cycle_app.sources.china.repository import ChineseProjectsDatabase

    db = ChineseProjectsDatabase(tmp_path / "test.db")
    try:
        book_id, _created = db.upsert_book_with_source(
            cn_title="Test Book",
            title_normalized="testbook",
            domain="www.timotxt.com",
            book_url="https://www.timotxt.com/123",
            external_book_id="123",
            chapter_count=10,
        )
        assert book_id > 0

        # Querying by bare domain should resolve the book stored under www. domain
        found = db.find_book_by_source("timotxt.com", "123")
        assert found is not None
        assert int(found["id"]) == book_id

        # Querying by www domain should also resolve it
        found_www = db.find_book_by_source("www.timotxt.com", "123")
        assert found_www is not None
        assert int(found_www["id"]) == book_id
    finally:
        db.close()

