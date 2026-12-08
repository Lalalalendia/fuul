import json
from pathlib import Path

from full_cycle_app.sources.parsers.ixdzs8 import (
    expand_ixdzs8_catalog,
    extract_ixdzs8_toc_entries,
    parse_ixdzs8_toc_html,
)
from full_cycle_app.sources.parsers.request import SourceParseRequest
from full_cycle_app.sources.parsers.http_transport import parse_chapter_html
from full_cycle_app.sources.parsers.site_runtime import get_site_runtime


def test_ixdzs8_request_keeps_read_book_url(tmp_path: Path) -> None:
    # Проверяет канонический /read/<id>/ URL вместо несуществующего /book/<id>.html.
    chrome = tmp_path / "chrome.exe"
    chrome.write_bytes(b"")
    request = SourceParseRequest(
        source_url="https://ixdzs8.com/read/539129/",
        chrome_exe=str(chrome),
        profile_dir=str(tmp_path / "profile"),
    ).validate()

    assert request.domain == "ixdzs8.com"
    assert request.external_book_id == "539129"
    assert request.canonical_book_url == "https://ixdzs8.com/read/539129/"
    assert request.scan_payload()["url_template"] == "https://ixdzs8.com/read/{id}/"


def test_ixdzs8_toc_filters_book_links_and_restores_source_order() -> None:
    # Проверяет, что полный каталог сохраняет только pN главы текущей книги в порядке p1..pN.
    entries = [
        {"title": "latest", "url": "https://ixdzs8.com/read/539129/p457.html"},
        {"title": "other book", "url": "https://ixdzs8.com/read/999999/p1.html"},
        {"title": "chapter two", "url": "https://ixdzs8.com/read/539129/p2.html"},
        {"title": "download", "url": "https://down7.ixdzs8.com/book/539129"},
        {"title": "chapter one", "url": "https://ixdzs8.com/read/539129/p1.html"},
        {"title": "duplicate", "url": "https://ixdzs8.com/read/539129/p2.html"},
    ]

    result = extract_ixdzs8_toc_entries(entries, 539129)

    assert [row["url"] for row in result] == [
        "https://ixdzs8.com/read/539129/p1.html",
        "https://ixdzs8.com/read/539129/p2.html",
        "https://ixdzs8.com/read/539129/p457.html",
    ]


def test_ixdzs8_toc_html_keeps_distinct_pages_with_same_title() -> None:
    # Проверяет, что одинаковые соседние названия не приводят к потере реальной главы.
    html = """
    <div id="catalog">
      <a href="p2.html">Повторяющееся название</a>
      <a href="p1.html">Первая глава</a>
      <a href="p3.html">Повторяющееся название</a>
      <a href="/read/999999/p1.html">Чужая книга</a>
    </div>
    """

    result = parse_ixdzs8_toc_html(html, base_url="https://ixdzs8.com/read/539129/", book_id=539129)

    assert [row["url"] for row in result] == [
        "https://ixdzs8.com/read/539129/p1.html",
        "https://ixdzs8.com/read/539129/p2.html",
        "https://ixdzs8.com/read/539129/p3.html",
    ]
    assert [row["title"] for row in result] == [
        "Первая глава",
        "Повторяющееся название",
        "Повторяющееся название",
    ]


def test_ixdzs8_text_config_targets_page_content() -> None:
    # Current ixdzs8 content is a section; keep page-content only as legacy fallback.
    config = json.loads(Path("src/full_cycle_app/resources/source_parser/config_lxml_parser.json").read_text(encoding="utf-8"))
    site = config["ixdzs8.com"]

    assert site["content_css"] == ["section", ".page-content"]
    assert ".chapter-next.chapter-paging" in site["next_css"]


def test_ixdzs8_service_read_now_link_does_not_steal_first_chapter() -> None:
    html = """
    <div>
      <a href="p1.html">立即阅读</a>
      <a href="p1.html">第一章 真正章节</a>
      <a href="p2.html">第二章 继续</a>
    </div>
    """

    result = parse_ixdzs8_toc_html(
        html,
        base_url="https://ixdzs8.com/read/539129/",
        book_id=539129,
    )

    assert [row["title"] for row in result] == ["第一章 真正章节", "第二章 继续"]


def test_ixdzs8_normal_chapter_fixture_uses_section_content() -> None:
    html = Path("tests/fixtures/ixdzs8_chapter_normal.html").read_text(encoding="utf-8")
    selectors = get_site_runtime("ixdzs8.com").chapter_selector_dict()

    parsed = parse_chapter_html(
        html,
        title="第一章 测试章节",
        url="https://ixdzs8.com/read/539129/p1.html",
        selectors=selectors,
    )

    assert "普通章节正文第一段" in parsed["text"]
    assert "只依赖旧的 page-content" in parsed["text"]


class _FakeChapterLinks:
    def __init__(self, page):
        self.page = page

    def count(self) -> int:
        # Возвращает текущее число ссылок главы в fake DOM.
        return self.page.chapter_count


class _FakeButton:
    def __init__(self, page):
        self.page = page
        self.first = self

    def count(self) -> int:
        # Сообщает, что кнопка полного каталога существует.
        return 1

    def is_visible(self) -> bool:
        # Сообщает, что кнопка доступна для клика.
        return True

    def click(self, **_kwargs) -> None:
        # Эмулирует раскрытие полного каталога одним кликом.
        self.page.clicked = True
        self.page.chapter_count = self.page.expected_count


class _FakePage:
    def __init__(self, expected_count: int):
        # Создаёт минимальный fake Playwright page для проверки раскрытия каталога.
        self.expected_count = expected_count
        self.chapter_count = 8
        self.clicked = False

    def locator(self, _selector: str):
        # Возвращает fake locator chapter links.
        return _FakeChapterLinks(self)

    def get_by_text(self, _pattern, exact: bool = False):
        # Возвращает fake кнопку полного каталога.
        return _FakeButton(self)

    def wait_for_timeout(self, _timeout_ms: int) -> None:
        # Не задерживает unit test при эмуляции браузера.
        return None


def test_ixdzs8_full_catalog_click_waits_for_expected_chapter_count() -> None:
    # Проверяет фактический click-flow «查看完整章节目录» до полного числа глав.
    page = _FakePage(expected_count=457)

    count = expand_ixdzs8_catalog(page, book_id=539129, expected_count=457, timeout_sec=5)

    assert page.clicked is True
    assert count == 457
