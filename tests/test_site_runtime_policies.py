from __future__ import annotations

from pathlib import Path

from full_cycle_app.sources.china.service import parse_book_page
from full_cycle_app.sources.parsers.site_runtime import get_site_runtime


class _Locator:
    def __init__(self, count: int = 0, visible: bool = True):
        self._count = int(count)
        self._visible = bool(visible)

    @property
    def first(self):
        return self

    def count(self) -> int:
        return self._count

    def is_visible(self) -> bool:
        return self._visible and self._count > 0


class _Page:
    def __init__(self, counts: dict[str, int] | None = None):
        self.counts = dict(counts or {})
        self.waits: list[int] = []

    def locator(self, selector: str):
        return _Locator(self.counts.get(selector, 0))

    def wait_for_timeout(self, milliseconds: int):
        self.waits.append(int(milliseconds))


def test_timotxt_transport_policy_is_strict_http_only() -> None:
    site = get_site_runtime("timotxt.com")

    assert site.catalog_transport_order() == ("HTTP_DIRECT",)
    assert site.chapter_transport_order(requested_mode="auto") == ("HTTP_DIRECT",)
    assert site.chapter_transport_order(requested_mode="external_chrome") == ("HTTP_DIRECT",)


def test_69shuba_toc_readiness_is_owned_by_site_module() -> None:
    site = get_site_runtime("69shuba.com")
    page = _Page()
    decision = site.browser_readiness(
        page,
        page_url="https://www.69shuba.com/book/123/",
        html_text="<html></html>",
        wait_css=[],
    )
    assert decision.ready is True
    assert decision.settle_ms == 0
    assert page.waits == [700]


def test_69shuba_recommendation_shell_is_missing_but_real_book_is_not() -> None:
    shell = "<html><body><h2>推荐小说</h2></body></html>"
    parsed = parse_book_page(
        url="https://www.69shuba.com/book/123.htm",
        html_text=shell,
    )
    assert parsed.exists is False
    assert parsed.status_text == "missing"

    real = """
    <html><body>
      <div class="booknav2"><h1><a href="/book/123.htm">真正的书</a></h1></div>
      <div class="addbtn"><a class="btn" href="/book/123/">开始阅读</a></div>
      <div id="tagul"><a>科幻</a><a>系统</a></div>
      <h2>推荐小说</h2>
    </body></html>
    """
    parsed = parse_book_page(
        url="https://www.69shuba.com/book/123.htm",
        html_text=real,
    )
    assert parsed.exists is True
    assert parsed.cn_title == "真正的书"
    assert parsed.tags == ["科幻", "系统"]


def test_101kks_access_error_and_tags_are_site_owned() -> None:
    denied = parse_book_page(
        url="https://101kks.com/book/8011.html",
        html_text="<html><body>錯誤原因：對不起，依照其他人</body></html>",
    )
    assert denied.exists is False
    assert denied.status_text == "missing"

    parsed = parse_book_page(
        url="https://101kks.com/book/8011.html",
        html_text="""
        <html><body>
          <h1>测试书</h1>
          <ul class="infolist"><li>321章节数</li></ul>
          <div id="tagul"><a>玄幻</a><a>系统</a></div>
        </body></html>
        """,
    )
    assert parsed.exists is True
    assert parsed.chapter_count == 321
    assert parsed.tags == ["玄幻", "系统"]


def test_common_workers_do_not_own_known_site_rules() -> None:
    root = Path(__file__).resolve().parents[1]
    common_files = [
        root / "src/full_cycle_app/sources/china/service.py",
        root / "src/full_cycle_app/sources/china/worker.py",
        root / "src/full_cycle_app/sources/parsers/scan_worker.py",
        root / "src/full_cycle_app/sources/parsers/batch_catalog_worker.py",
    ]
    forbidden = ("101kks", "69shuba", "timotxt", "qidiy", "ixdzs8", "twbook", "twkan")
    for path in common_files:
        text = path.read_text(encoding="utf-8").lower()
        hits = [name for name in forbidden if name in text]
        assert not hits, f"site-specific rules leaked into {path.name}: {hits}"


def test_timotxt_valid_toc_wins_over_benign_cloudflare_string() -> None:
    site = get_site_runtime("timotxt.com")
    html = """
    <html><head><script src="/cdn-cgi/scripts/7d0fa10a/cloudflare-static/rocket-loader.min.js"></script></head>
    <body>
      <div class="all"><a href="/2511556748/1.html">第一章</a></div>
      <footer>Cloudflare CDN asset</footer>
    </body></html>
    """

    assert site.looks_like_verification(
        html,
        page_url="https://www.timotxt.com/2511556748/dir",
    ) is False


def test_timotxt_valid_chapter_wins_over_benign_cloudflare_string() -> None:
    site = get_site_runtime("timotxt.com")
    html = """
    <html><body>
      <h1>第一章</h1>
      <div class="chapter-content">这是正常的章节正文。</div>
      <script src="/cdn-cgi/scripts/7d0fa10a/cloudflare-static/rocket-loader.min.js"></script>
    </body></html>
    """

    assert site.looks_like_verification(
        html,
        page_url="https://www.timotxt.com/2511556748/1.html",
    ) is False


def test_timotxt_real_cloudflare_challenge_is_still_rejected() -> None:
    site = get_site_runtime("timotxt.com")
    html = """
    <html><head><title>Just a moment...</title></head>
    <body><script src="/cdn-cgi/challenge-platform/h/g/orchestrate/chl_page/v1"></script></body></html>
    """

    assert site.looks_like_verification(
        html,
        page_title="Just a moment...",
        page_url="https://www.timotxt.com/2511556748/dir",
    ) is True
