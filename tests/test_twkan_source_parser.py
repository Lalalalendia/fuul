from __future__ import annotations

from pathlib import Path

from full_cycle_app.sources.parsers.http_transport import chapter_requires_navigation, parse_chapter_html
from full_cycle_app.sources.parsers.request import SourceParseRequest
from full_cycle_app.sources.parsers.site_profiles import (
    SiteParserProfile,
    SiteParserProfileStore,
    extract_profile_toc_entries,
    get_site_parser_profile,
)


def test_twkan_profile_uses_ajax_catalog_and_static_chapter_pages(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)

    profile = get_site_parser_profile("https://twkan.com/book/90008.html")

    assert profile is not None
    assert profile.extract_book_id("https://twkan.com/book/90008.html") == "90008"
    assert profile.book_url_template == "https://twkan.com/book/{id}.html"
    assert profile.toc_url_template == "https://twkan.com/ajax_novels/chapterlist/{id}.html"
    assert profile.format_toc_url(90008) == "https://twkan.com/ajax_novels/chapterlist/90008.html"
    assert profile.toc_expand_css == []
    assert profile.chapter_next_css == []
    assert profile.max_pages == 1
    assert chapter_requires_navigation(profile.chapter_selector_dict()) is False


def test_twkan_old_saved_profile_is_repaired_at_runtime(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    store = SiteParserProfileStore()
    store.save_profiles([
        SiteParserProfile(
            name="Old TWKan",
            domains=["www.twkan.com"],
            book_url_template="https://twkan.com/book/{id}.html",
            toc_url_template="https://twkan.com/book/{id}/index.html",
            toc_link_css=[".catalog a"],
            toc_expand_css=["#loadmore"],
            chapter_content_css=["#txtcontent0"],
            chapter_next_css=["a.next"],
            max_pages=2,
        )
    ])

    profile = get_site_parser_profile("twkan.com")

    assert profile is not None
    assert profile.toc_url_template == "https://twkan.com/ajax_novels/chapterlist/{id}.html"
    assert profile.toc_link_css == ["ul li a[href*='/txt/']", "li a[href*='/txt/']"]
    assert profile.toc_expand_css == []
    assert profile.chapter_content_css == ["#txtcontent0", "#txtcontent", ".txtnav"]
    assert profile.chapter_next_css == []
    assert profile.max_pages == 1


def test_twkan_request_keeps_book_url_but_scanner_uses_profile(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    chrome = tmp_path / "chrome.exe"
    chrome.write_bytes(b"")

    request = SourceParseRequest(
        source_url="https://twkan.com/book/90008.html",
        chrome_exe=str(chrome),
        profile_dir=str(tmp_path / "profile"),
    ).validate()

    assert request.external_book_id == "90008"
    assert request.canonical_book_url == "https://twkan.com/book/90008.html"
    assert request.scan_payload()["url_template"] == "https://twkan.com/book/{id}.html"


def test_twkan_ajax_catalog_extractor_keeps_only_chapter_links() -> None:
    html = """
    <ul>
      <li><a href="/txt/90008/51197462">第1章 世界之初</a></li>
      <li><a href="/txt/90008/51197463">第2章 誕生形體</a></li>
      <li><a href="/book/99999.html">另一本文</a></li>
    </ul>
    """

    rows = extract_profile_toc_entries(
        html,
        base_url="https://twkan.com/ajax_novels/chapterlist/90008.html",
        selectors=["ul li a[href*='/txt/']", "li a[href*='/txt/']"],
    )

    assert rows == [
        {"title": "第1章 世界之初", "url": "https://twkan.com/txt/90008/51197462"},
        {"title": "第2章 誕生形體", "url": "https://twkan.com/txt/90008/51197463"},
    ]


def test_twkan_chapter_parser_accepts_current_content_container() -> None:
    html = """
    <html><body>
      <h1>第1章 世界之初</h1>
      <div id="txtcontent0">
        <p>第一段正文，這裡是足夠長的測試文字。</p>
        <p>第二段正文，仍然屬於同一章。</p>
      </div>
    </body></html>
    """

    parsed = parse_chapter_html(
        html,
        title="第1章 世界之初",
        url="https://twkan.com/txt/90008/51197462",
        selectors={
            "content_css": ["#txtcontent0", "#txtcontent", ".txtnav"],
            "remove_css": ["script", "style", "noscript"],
            "next_css": [],
            "min_text_len": 0,
            "max_pages": 1,
        },
    )

    assert "第一段正文" in parsed["text"]
    assert "第二段正文" in parsed["text"]


def test_twkan_http_first_catalog_fetches_ajax_endpoint(tmp_path: Path, monkeypatch) -> None:
    # Integration guard: the active batch scanner must never scrape the partial /index.html shell.
    monkeypatch.chdir(tmp_path)

    import sys
    import types

    if "PyQt6.QtCore" not in sys.modules:
        class _Signal:
            def emit(self, *_args, **_kwargs) -> None:
                return None

        class _QObject:
            def __init__(self, *_args, **_kwargs) -> None:
                pass

        def _pyqt_signal(*_args, **_kwargs):
            return _Signal()

        def _pyqt_slot(*_args, **_kwargs):
            def decorate(fn):
                return fn
            return decorate

        pyqt6 = types.ModuleType("PyQt6")
        qtcore = types.ModuleType("PyQt6.QtCore")
        qtcore.QObject = _QObject
        qtcore.pyqtSignal = _pyqt_signal
        qtcore.pyqtSlot = _pyqt_slot
        pyqt6.QtCore = qtcore
        sys.modules["PyQt6"] = pyqt6
        sys.modules["PyQt6.QtCore"] = qtcore

    from full_cycle_app.sources.parsers.batch_catalog_worker import SourceCatalogBatchWorker
    from full_cycle_app.sources.parsers.http_transport import HTTP_DIRECT, SourceFetchResult

    class FakeDb:
        def __init__(self) -> None:
            self.toc_source_url = ""
            self.entries: list[dict] = []

        def upsert_book_with_source(self, **_kwargs):
            return 91, True

        def replace_book_toc_entries(self, *, book_id: int, source_url: str, entries: list[dict]):
            assert book_id == 91
            self.toc_source_url = source_url
            self.entries = [dict(row) for row in entries]

        def replace_book_tags(self, **_kwargs):
            return None

    class FakeTransport:
        def __init__(self) -> None:
            self.urls: list[str] = []

        def fetch(self, url: str, *, timeout_sec: int = 20) -> SourceFetchResult:
            self.urls.append(url)
            if url == "https://twkan.com/book/90008.html":
                html = "<html><body><h1>我在希臘當先知</h1></body></html>"
            elif url == "https://twkan.com/ajax_novels/chapterlist/90008.html":
                html = """
                <ul>
                  <li><a href="/txt/90008/51197462">第1章 世界之初</a></li>
                  <li><a href="/txt/90008/51197463">第2章 誕生形體</a></li>
                </ul>
                """
            else:
                raise AssertionError(f"unexpected URL: {url}")
            return SourceFetchResult(html=html, final_url=url, mode=HTTP_DIRECT, status_code=200)

    worker = SourceCatalogBatchWorker(tmp_path / "source.sqlite3")
    db = FakeDb()
    transport = FakeTransport()
    result = worker._process_job_without_navigation(
        db=db,
        job={
            "project_id": 1,
            "source_url": "https://twkan.com/book/90008.html",
            "domain": "twkan.com",
            "url_template": "https://twkan.com/book/{id}.html",
            "external_book_id": "90008",
            "timeout_sec": 20,
            "chrome_exe": "chrome.exe",
            "profile_dir": "profile",
        },
        mode=HTTP_DIRECT,
        http_transport=transport,
        ext=None,
    )

    assert transport.urls == [
        "https://twkan.com/book/90008.html",
        "https://twkan.com/ajax_novels/chapterlist/90008.html",
    ]
    assert result["toc_count"] == 2
    assert db.toc_source_url == "https://twkan.com/ajax_novels/chapterlist/90008.html"
    assert [row["url"] for row in db.entries] == [
        "https://twkan.com/txt/90008/51197462",
        "https://twkan.com/txt/90008/51197463",
    ]
