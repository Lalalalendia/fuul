from __future__ import annotations

from pathlib import Path
from urllib.parse import parse_qs, urlparse

from full_cycle_app.sources.china.service import parse_book_page
from full_cycle_app.sources.parsers.chapter_pipeline import (
    build_chapter_execution_plan,
    extract_chapter_page,
    next_chapter_page_url,
)
from full_cycle_app.sources.parsers.request import SourceParseRequest
from full_cycle_app.sources.parsers.site_profiles import get_site_parser_profile
from full_cycle_app.sources.parsers.site_runtime import get_site_runtime


def test_ffxs8_book_url_is_recognized_by_single_book_flow(tmp_path: Path):
    url = "https://www.ffxs8.com/trxs/19867.html"
    profile = get_site_parser_profile(url)
    assert profile is not None
    assert profile.extract_book_id(url) == "19867"
    assert profile.format_book_url("19867") == url
    assert profile.format_toc_url("19867") == url

    chrome = tmp_path / "chrome.exe"
    chrome.write_bytes(b"")
    request = SourceParseRequest(
        source_url=url,
        chrome_exe=str(chrome),
        profile_dir=str(tmp_path / "profile"),
    ).validate()
    assert request.external_book_id == "19867"
    assert request.canonical_book_url == url
    assert request.scan_payload()["url_template"] == "https://www.ffxs8.com/trxs/{id}.html"


def _book_html(*, logical_count: int = 3, physical_count: int = 4) -> str:
    links = "\n".join(
        f'<a href="/trxs/19867/{index}.html">第{index}节</a>'
        for index in range(1, physical_count + 1)
    )
    return f"""
    <html><body>
      <h1>测试同人小说(1-{logical_count})</h1>
      <section id="catalogue">{links}</section>
      <a href="/trxs/99999/1.html">别的书</a>
    </body></html>
    """


def _part(*lines: str) -> str:
    body = "<br/>".join(lines)
    return f"""
    <html><body>
      <div class="article clearfix">
        <h1>测试小说 第1节</h1>
        <div class="content">{body}</div>
        <div class="mPage"><a href="#">下一节</a></div>
      </div>
    </body></html>
    """


def test_ffxs8_normal_book_page_with_benign_cloudflare_text_is_not_verification():
    base = "https://www.ffxs8.com/trxs/19867.html"
    runtime = get_site_runtime(base)
    html = _book_html(logical_count=3, physical_count=4).replace(
        "</body>",
        "<script>window.cdnVendor = 'cloudflare'; window.verification = 'telemetry';</script></body>",
    )
    assert runtime.looks_like_verification(
        html,
        page_title="测试同人小说(1-3)",
        page_url=base,
    ) is False


def test_ffxs8_real_cloudflare_challenge_is_still_detected():
    base = "https://www.ffxs8.com/trxs/19867.html"
    runtime = get_site_runtime(base)
    html = """
    <html><head><title>Just a moment...</title></head><body>
      <div id="cf-challenge">Checking your browser</div>
      <script src="/cdn-cgi/challenge-platform/scripts/jsd/main.js"></script>
    </body></html>
    """
    assert runtime.looks_like_verification(
        html,
        page_title="Just a moment...",
        page_url=base,
    ) is True


def test_ffxs8_real_chapter_content_wins_over_benign_verification_words():
    url = "https://www.ffxs8.com/trxs/19867/56.html"
    runtime = get_site_runtime(url)
    html = _part(
        "056章 测试标题",
        "cloudflare verification telemetry is mentioned in a script-like footer",
        "这是足够长的真实正文。" * 20,
    )
    assert runtime.looks_like_verification(
        html,
        page_title="第56节",
        page_url=url,
    ) is False


def test_ffxs8_physical_toc_filters_other_books_and_sorts_sections():
    base = "https://www.ffxs8.com/trxs/19867.html"
    html = """
    <html><body>
      <h1>测试同人小说(1-3)</h1>
      <section id="latest">
        <a href="/trxs/19867/3.html">第3节 最新</a>
        <a href="/trxs/19867/2.html">第2节 最新</a>
      </section>
      <section id="catalogue">
        <a href="/trxs/19867/1.html">第1节 开始</a>
        <a href="/trxs/19867/2.html">第2节 正文</a>
        <a href="/trxs/19867/3.html">第3节 正文</a>
      </section>
      <a href="/trxs/99999/1.html">别的书</a>
      <a href="/trxs/19867.html">返回书页</a>
      <a href="/trxs/index_2.html">分类分页</a>
    </body></html>
    """
    runtime = get_site_runtime(base)
    entries = runtime.extract_toc_entries(html, base_url=base, book_id="19867")
    assert [(row["title"], row["url"]) for row in entries] == [
        ("第1节 开始", "https://www.ffxs8.com/trxs/19867/1.html"),
        ("第2节 正文", "https://www.ffxs8.com/trxs/19867/2.html"),
        ("第3节 正文", "https://www.ffxs8.com/trxs/19867/3.html"),
    ]

    parsed = parse_book_page(url=base, html_text=html, final_url=base)
    assert parsed.exists
    assert parsed.external_book_id == "19867"
    # Header count is logical chapter count, not physical 第N节 count.
    assert parsed.chapter_count == 3


def test_ffxs8_collect_toc_reconstructs_logical_chapters_from_physical_slices():
    base = "https://www.ffxs8.com/trxs/19867.html"
    book_html = _book_html(logical_count=3, physical_count=4)
    pages = {
        "https://www.ffxs8.com/trxs/19867/1.html": _part(
            "书籍简介垃圾",
            "001章 第一章标题",
            "A1",
            "A2",
        ),
        "https://www.ffxs8.com/trxs/19867/2.html": _part(
            "A3-第一章尾巴",
            "002章 第二章标题",
            "B1",
        ),
        "https://www.ffxs8.com/trxs/19867/3.html": _part(
            "B2-第二章继续",
            "B3-第二章继续",
        ),
        "https://www.ffxs8.com/trxs/19867/4.html": _part(
            "B4-第二章尾巴",
            "003章 第三章标题",
            "C1",
        ),
    }
    logs: list[str] = []
    runtime = get_site_runtime(base)
    collection = runtime.collect_toc_entries(
        book_html,
        first_url=base,
        book_id="19867",
        fetch_html=lambda url: pages[url],
        max_items=5000,
        log_fn=logs.append,
    )

    assert [row["title"] for row in collection.entries] == [
        "第1章 第一章标题",
        "第2章 第二章标题",
        "第3章 第三章标题",
    ]
    assert len(collection.entries) == 3

    meta = [parse_qs(urlparse(row["url"]).query) for row in collection.entries]
    assert meta[0]["fc_chapter"] == ["1"]
    assert meta[0]["fc_end"] == ["2"]
    assert meta[1]["fc_chapter"] == ["2"]
    assert meta[1]["fc_end"] == ["4"]
    assert meta[2]["fc_chapter"] == ["3"]
    assert meta[2]["fc_end"] == ["4"]
    assert any("logical TOC ready" in line for line in logs)


def test_ffxs8_logical_chapter_stitches_slice_tail_and_stops_before_next_heading():
    logical_url = "https://www.ffxs8.com/trxs/19867/1.html?fc_chapter=1&fc_end=2"
    title = "第1章 第一章标题"
    html1 = _part(
        "书籍简介垃圾",
        "001章 第一章标题",
        "A1",
        "A2",
    )
    html2 = _part(
        "A3-第一章尾巴",
        "002章 第二章标题",
        "B1-不应进入第一章",
    )

    plan = build_chapter_execution_plan(logical_url)
    assert plan.transport_order == ("HTTP_DIRECT", "BROWSER_NAV")
    assert plan.selectors.max_pages >= 2
    assert plan.selectors.next_css

    page1 = extract_chapter_page(
        html1,
        page_url="https://www.ffxs8.com/trxs/19867/1.html",
        plan=plan,
        title_hint=title,
    )
    assert page1.text == "A1\nA2"

    next_url = next_chapter_page_url(
        html1,
        page_url="https://www.ffxs8.com/trxs/19867/1.html",
        plan=plan,
        logical_url=logical_url,
        title_hint=title,
    )
    assert urlparse(next_url).path == "/trxs/19867/2.html"
    assert parse_qs(urlparse(next_url).query)["fc_chapter"] == ["1"]

    page2 = extract_chapter_page(
        html2,
        page_url=next_url,
        plan=plan,
        title_hint=title,
    )
    assert page2.text == "A3-第一章尾巴"
    assert "第二章标题" not in page2.text
    assert "B1" not in page2.text

    assert next_chapter_page_url(
        html2,
        page_url=next_url,
        plan=plan,
        logical_url=logical_url,
        title_hint=title,
    ) == ""


def test_ffxs8_two_logical_chapters_can_start_in_same_physical_slice():
    html = _part(
        "A3-第一章尾巴",
        "002章 第二章标题",
        "B1",
        "B2",
    )
    logical_url = "https://www.ffxs8.com/trxs/19867/2.html?fc_chapter=2&fc_end=2"
    plan = build_chapter_execution_plan(logical_url)
    page = extract_chapter_page(
        html,
        page_url=logical_url,
        plan=plan,
        title_hint="第2章 第二章标题",
    )
    assert page.text == "B1\nB2"
    assert "A3" not in page.text


def test_ffxs8_ebook_page_counters_are_removed_but_normal_numbers_remain():
    html = _part(
        "741章 六臂鬼物！",
        "正常正文 123 还在句子里。",
        "930",
        "4.2",
        "587  表面上。",
        "最后一句。",
    )
    logical_url = "https://www.ffxs8.com/trxs/19867/800.html?fc_chapter=741&fc_end=800"
    plan = build_chapter_execution_plan(logical_url)
    page = extract_chapter_page(
        html,
        page_url=logical_url,
        plan=plan,
        title_hint="第741章 六臂鬼物！",
    )
    assert "正常正文 123 还在句子里。" in page.text
    assert "\n930\n" not in f"\n{page.text}\n"
    assert "\n4.2\n" not in f"\n{page.text}\n"
    assert "表面上。" in page.text
    assert "587  表面上。" not in page.text


def test_ffxs8_chapter_shell_without_content_is_not_usable():
    url = "https://ffxs8.com/trxs/19867/56.html"
    runtime = get_site_runtime(url)
    shell = "<html><body><div class='article'><h1>第56节</h1></div></body></html>"
    assert not runtime.chapter_html_usable(
        shell,
        page_url=url,
        content_css=[".article .content", ".content"],
    )


def test_ffxs8_http_transport_returns_one_logical_chapter_not_physical_sections():
    from full_cycle_app.sources.parsers.http_transport import (
        HTTP_DIRECT,
        SourceFetchResult,
        fetch_chunk_without_navigation,
    )

    logical_url = "https://www.ffxs8.com/trxs/19867/1.html?fc_chapter=1&fc_end=2"
    html_by_path = {
        "/trxs/19867/1.html": _part("001章 第一章标题", "A1" * 30, "A2" * 30),
        "/trxs/19867/2.html": _part("A3" * 30, "002章 第二章标题", "B1" * 30),
    }

    class FakeHttp:
        def fetch(self, url: str, *, timeout_sec: int = 20):
            parsed = urlparse(url)
            return SourceFetchResult(
                html=html_by_path[parsed.path],
                final_url=f"https://www.ffxs8.com{parsed.path}",
                mode=HTTP_DIRECT,
                status_code=200,
            )

    plan = build_chapter_execution_plan(logical_url)
    pages, removed = fetch_chunk_without_navigation(
        [{"chapter_title": "第1章 第一章标题", "chapter_url": logical_url}],
        selectors=plan.selectors,
        mode=HTTP_DIRECT,
        http_transport=FakeHttp(),
        timeout_sec=20,
    )
    assert removed == 0
    assert len(pages) == 1
    assert "=== 第1章 第一章标题 ===" in pages[0]
    assert "A1" in pages[0] and "A2" in pages[0] and "A3" in pages[0]
    assert "B1" not in pages[0]
    assert "第二章标题" not in pages[0]


def test_ffxs8_browser_toc_scans_physical_slices_in_bounded_fetch_batches_without_navigation():
    base = "https://www.ffxs8.com/trxs/19867.html"
    book_html = _book_html(logical_count=3, physical_count=45)
    html_by_path = {
        f"/trxs/19867/{index}.html": _part(f"технический кусок {index}")
        for index in range(1, 46)
    }
    html_by_path["/trxs/19867/1.html"] = _part("001章 Первая", "A1")
    html_by_path["/trxs/19867/21.html"] = _part("A-tail", "002章 Вторая", "B1")
    html_by_path["/trxs/19867/41.html"] = _part("B-tail", "003章 Третья", "C1")

    class FakePage:
        def __init__(self):
            self.evaluate_batches: list[list[str]] = []
            self.waits: list[int] = []

        def goto(self, *_args, **_kwargs):
            raise AssertionError("ffxs8 browser TOC must not navigate through physical slices")

        def evaluate(self, _script, payload):
            urls = list(payload["urls"])
            self.evaluate_batches.append(urls)
            assert len(urls) <= 20
            assert int(payload["concurrency"]) == 3
            rows = []
            for url in urls:
                path = urlparse(url).path
                rows.append(
                    {
                        "requestedUrl": url,
                        "url": f"https://www.ffxs8.com{path}",
                        "status": 200,
                        "ok": True,
                        "text": html_by_path[path],
                        "error": "",
                    }
                )
            return rows

        def wait_for_timeout(self, milliseconds):
            self.waits.append(int(milliseconds))

    page = FakePage()
    logs: list[str] = []
    runtime = get_site_runtime(base)
    assert runtime.has_browser_toc_collector

    collection = runtime.collect_toc_entries_browser(
        page,
        book_html,
        first_url=base,
        book_id="19867",
        max_items=5000,
        timeout_sec=20,
        stop_cb=lambda: False,
        log_fn=logs.append,
    )

    assert collection is not None
    assert [row["title"] for row in collection.entries] == [
        "第1章 Первая",
        "第2章 Вторая",
        "第3章 Третья",
    ]
    assert len(page.evaluate_batches) == 3
    assert [len(batch) for batch in page.evaluate_batches] == [20, 20, 5]
    assert all(url.startswith("/trxs/19867/") for batch in page.evaluate_batches for url in batch)
    assert any("browser streaming scan" in line for line in logs)
    assert any("browser batch 3/3" in line for line in logs)
