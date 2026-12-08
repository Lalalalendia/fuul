from __future__ import annotations

from full_cycle_app.sources.china.service import parse_book_page
from full_cycle_app.sources.parsers.builtin_sites import site_ttks_tw as ttks
from full_cycle_app.sources.parsers.chapter_pipeline import (
    build_chapter_execution_plan,
    chapter_html_is_usable,
    extract_chapter_page,
    next_chapter_page_url,
)
from full_cycle_app.sources.parsers.site_profiles import get_site_parser_profile
from full_cycle_app.sources.parsers.site_runtime import get_site_runtime


BOOK = "sheishuowozuodemofakapaiyouwenti"
INDEX = f"https://ttks.tw/novel/chapters/{BOOK}/index.html"


def test_ttks_profile_accepts_slug_book_url_and_disables_false_pagination() -> None:
    profile = get_site_parser_profile(INDEX)
    assert profile is not None
    assert profile.extract_book_id(INDEX) == BOOK
    assert profile.format_book_url(BOOK) == INDEX
    assert profile.format_toc_url(BOOK) == INDEX

    plan = build_chapter_execution_plan(f"https://ttks.tw/novel/chapters/{BOOK}/1.html")
    assert plan.selectors.max_pages == 1
    assert plan.selectors.next_css == []
    assert plan.transport_order == ("HTTP_DIRECT", "BROWSER_FETCH", "BROWSER_NAV")


def test_ttks_toc_uses_full_catalogue_dom_order_and_keeps_unnumbered_insert() -> None:
    html = f"""
    <html><body>
      <h1>誰說我做的魔法卡牌有問題？</h1>
      <h3>最新章節</h3>
      <a href="/novel/chapters/{BOOK}/5.html">第4章 最新</a>
      <a href="/novel/chapters/{BOOK}/3.html">第3章 最新</a>
      <h3>誰說我做的魔法卡牌有問題？ 全部章節</h3>
      <div class="catalogue">
        <a href="/novel/chapters/{BOOK}/1.html">第1章這張〖心變〗是你做的麼？</a>
        <a href="/novel/chapters/{BOOK}/2.html">第2章〖魔法筒〗跟〖枯萎〗</a>
        <a href="/novel/chapters/{BOOK}/3.html">第3章召喚卡〖傑尼龜〗</a>
        <a href="/novel/chapters/{BOOK}/4.html">新書求追讀跟月票呀</a>
        <a href="/novel/chapters/{BOOK}/5.html">第4章不是哥們，你把我當豬殺呢</a>
      </div>
    </body></html>
    """
    rows = ttks.extract_toc_entries(html, base_url=INDEX, book_id=BOOK)
    assert [(row["title"], row["url"], row["num"]) for row in rows] == [
        (
            "第1章這張〖心變〗是你做的麼？",
            f"https://ttks.tw/novel/chapters/{BOOK}/1.html",
            1,
        ),
        (
            "第2章〖魔法筒〗跟〖枯萎〗",
            f"https://ttks.tw/novel/chapters/{BOOK}/2.html",
            2,
        ),
        (
            "第3章召喚卡〖傑尼龜〗",
            f"https://ttks.tw/novel/chapters/{BOOK}/3.html",
            3,
        ),
        (
            "新書求追讀跟月票呀",
            f"https://ttks.tw/novel/chapters/{BOOK}/4.html",
            None,
        ),
        (
            "第4章不是哥們，你把我當豬殺呢",
            f"https://ttks.tw/novel/chapters/{BOOK}/5.html",
            4,
        ),
    ]

    parsed = parse_book_page(url=INDEX, html_text=html, final_url=INDEX)
    assert parsed.exists is True
    assert parsed.external_book_id == BOOK
    # Exact logical entry count, not max visible semantic chapter number.
    assert parsed.chapter_count == 5


def test_ttks_toc_fallback_keeps_last_duplicate_positions_without_sorting_titles() -> None:
    html = f"""
    <html><body>
      <h1>測試</h1>
      <a href="/novel/chapters/{BOOK}/3.html">第3章 最新</a>
      <a href="/novel/chapters/{BOOK}/1.html">第1章</a>
      <a href="/novel/chapters/{BOOK}/2.html">公告</a>
      <a href="/novel/chapters/{BOOK}/3.html">第2章</a>
      <a href="/novel/chapters/{BOOK}/4.html">第3章</a>
    </body></html>
    """
    rows = ttks.extract_toc_entries(html, base_url=INDEX, book_id=BOOK)
    assert [row["url"].rsplit("/", 1)[-1] for row in rows] == ["1.html", "2.html", "3.html", "4.html"]
    assert [row["title"] for row in rows] == ["第1章", "公告", "第2章", "第3章"]


def test_ttks_chapter_extractor_chooses_reader_body_and_drops_navigation() -> None:
    url = f"https://ttks.tw/novel/chapters/{BOOK}/1.html"
    prose = "古辛走進店裡，開始整理今天要製作的卡牌。" * 18
    html = f"""
    <html><body>
      <div class="content"><a href="/">首頁</a></div>
      <div class="content">廣告區</div>
      <h1>第1章這張〖心變〗是你做的麼？</h1>
      <div class="content">作者：佚名</div>
      <div class="content">
        {prose}<br>
        第二段正文仍然屬於本章。<br>
        <a href="/novel/chapters/{BOOK}/2.html" id="linkNext">下一章</a>
      </div>
    </body></html>
    """
    plan = build_chapter_execution_plan(url)
    assert chapter_html_is_usable(html, page_url=url, plan=plan) is True
    page = extract_chapter_page(html, page_url=url, plan=plan, title_hint="第1章這張〖心變〗是你做的麼？")
    assert "古辛走進店裡" in page.text
    assert "第二段正文仍然屬於本章" in page.text
    assert "首頁" not in page.text
    assert "下一章" not in page.text
    # #linkNext is next logical chapter, never physical continuation.
    assert next_chapter_page_url(html, page_url=url, plan=plan) == ""


def test_ttks_chapter_shell_or_index_is_not_accepted_as_reader_text() -> None:
    chapter_url = f"https://ttks.tw/novel/chapters/{BOOK}/1.html"
    shell = f"""
    <html><body>
      <h1>第1章</h1>
      <nav><a href="/">首頁</a><a href="{INDEX}">目錄</a></nav>
    </body></html>
    """
    plan = build_chapter_execution_plan(chapter_url)
    assert chapter_html_is_usable(shell, page_url=chapter_url, plan=plan) is False
    assert ttks.is_chapter_url(chapter_url) is True
    assert ttks.is_chapter_url(INDEX) is False


def test_ttks_verification_or_404_shell_is_not_usable() -> None:
    chapter_url = f"https://ttks.tw/novel/chapters/{BOOK}/1.html"
    plan = build_chapter_execution_plan(chapter_url)
    challenge = "<html><title>Just a moment...</title><div class='content'>Cloudflare verification challenge content long enough to look real.</div></html>"
    missing = "<html><h1>404</h1><div class='content'>页面不存在，请返回首页。</div></html>"
    assert chapter_html_is_usable(challenge, page_url=chapter_url, plan=plan) is False
    assert chapter_html_is_usable(missing, page_url=chapter_url, plan=plan) is False


def test_ttks_runtime_owns_custom_toc_and_chapter_extractors() -> None:
    runtime = get_site_runtime(INDEX)
    assert runtime.has_custom_toc_extractor is True
    assert runtime.profile is not None
    assert runtime.profile.primary_domain == "ttks.tw"


def test_ttks_browser_readiness_does_not_expose_broad_content_wrapper() -> None:
    url = f"https://ttks.tw/novel/chapters/{BOOK}/1.html"
    plan = build_chapter_execution_plan(url)
    assert ".content > p" in plan.selectors.content_css
    assert ".content" not in plan.selectors.content_css


def test_ttks_current_paragraph_reader_accepts_real_prose_with_residual_cloudflare_marker() -> None:
    url = f"https://ttks.tw/novel/chapters/{BOOK}/1.html"
    prose1 = "鄞城。陳叔來一份藍環毒液，古辛最近又在研究新的魔法卡牌。" * 5
    prose2 = "尹雪拿出心變卡牌詢問來源，店裡的談話仍然繼續。" * 5
    promo = "〖寫到這裡我希望讀者記一下我們域名 天天看小說超順暢，𝕥𝕥𝕜𝕤.𝕥𝕨任你讀 〗"
    html = f"""
    <html><head><script>window.cdn_provider='cloudflare';</script></head><body>
      <h1>第1章這張〖心變〗是你做的麼？</h1>
      <div class="content">
        <p>{prose1}</p>
        <p>{promo}</p>
        <p>{prose2}</p>
      </div>
    </body></html>
    """
    plan = build_chapter_execution_plan(url)
    runtime = get_site_runtime(url)
    assert runtime.looks_like_verification(html, page_title="第1章", page_url=url) is False
    decision = runtime.chapter_browser_readiness(
        None,
        page_url=url,
        html_text=html,
        content_css=list(plan.selectors.content_css),
    )
    assert decision.ready is True
    assert chapter_html_is_usable(html, page_url=url, plan=plan) is True
    page = extract_chapter_page(html, page_url=url, plan=plan, title_hint="第1章這張〖心變〗是你做的麼？")
    assert "鄞城" in page.text
    assert "尹雪" in page.text
    assert "天天看小說超順暢" not in page.text


def test_ttks_cloudflare_content_paragraph_is_not_chapter_readiness() -> None:
    url = f"https://ttks.tw/novel/chapters/{BOOK}/1.html"
    challenge = """
    <html><head><title>Just a moment...</title></head><body>
      <div class="content"><p>Cloudflare verification challenge. Verify you are human before continuing.</p></div>
      <script src="/cdn-cgi/challenge-platform/test.js"></script>
    </body></html>
    """
    plan = build_chapter_execution_plan(url)
    runtime = get_site_runtime(url)
    assert runtime.looks_like_verification(challenge, page_title="Just a moment...", page_url=url) is True
    decision = runtime.chapter_browser_readiness(
        None,
        page_url=url,
        html_text=challenge,
        content_css=list(plan.selectors.content_css),
    )
    assert decision.ready is False
    assert chapter_html_is_usable(challenge, page_url=url, plan=plan) is False


def test_ttks_inline_current_promo_suffix_is_removed_without_losing_prose() -> None:
    url = f"https://ttks.tw/novel/chapters/{BOOK}/1.html"
    before = "古辛外表看起來是白白淨淨頗為清秀的模樣，怎麼淨喜歡買這樣的材料呢。"
    promo = "天天看小說體驗棒，𝓽𝓽𝓴.𝓽𝔀超讚"
    after = "研究一下新東西。古辛隨意的回了一句。"
    html = f"""
    <html><body>
      <h1>第1章這張〖心變〗是你做的麼？</h1>
      <div class="content">
        <p>{before} {promo}</p>
        <p>{after}</p>
      </div>
    </body></html>
    """
    plan = build_chapter_execution_plan(url)
    page = extract_chapter_page(html, page_url=url, plan=plan, title_hint="第1章這張〖心變〗是你做的麼？")
    assert before in page.text
    assert after in page.text
    assert "天天看小說" not in page.text
    assert "𝓽𝓽𝓴.𝓽𝔀" not in page.text
    assert "超讚" not in page.text


def test_ttks_standalone_current_promo_variants_are_removed() -> None:
    samples = (
        "天天看小說體驗棒，𝓽𝓽𝓴.𝓽𝔀超讚",
        "本書首發 天天看小說體驗棒，𝘁𝘁𝗸.𝘁𝘄超讚 ,提供給你無錯章節，無亂序章節的閱讀體驗",
        "〖記住本站域名 天天看小說體驗棒，𝓽𝓽𝓴.𝓽𝔀超讚 〗",
    )
    for sample in samples:
        assert ttks._clean_extracted_text(sample) == ""
