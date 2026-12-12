"""Offline catalogue parity on curated fixtures, plus explicit stricter refusals."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[3]
SITES = ("69shuba", "101kanshu", "101kks")


def metadata_cases(runtime, site):
    from full_cycle_app.sources.china import service
    from selectolax.lexbor import LexborHTMLParser

    url = runtime.profile.format_book_url("123")
    card = (
        '<div class="booknav2"><h1><a href="/book/123.htm">静夜</a></h1></div>'
        '<div class="addbtn">开始阅读</div>'
        if site == "69shuba" else "<h1>静夜</h1>"
    )
    fallback = (
        '<meta name="keywords" content="仙侠,系统,仙侠"><p>共 93 章</p>'
    )
    tagged = (
        '<ul id="tagul"><li><a>仙侠</a></li><li><a>系统</a></li>'
        '<li><a>仙侠</a></li></ul><p>93章节数</p>'
    )
    cases = []
    for label, html, title, count, tags, status in (
        ("card", card + tagged, "静夜", 93, ["仙侠", "系统"], "ok"),
        ("keywords", card + fallback, "静夜", 93, ["仙侠", "系统"], "ok"),
        ("empty", "", "", 0, [], "empty"),
        ("verification", "<title>Verify you are human</title>", "", 0, [], "verification"),
        ("missing", "<p>推荐小说</p>" if site == "69shuba" else "<p>对不起，依照其他人</p>",
         "", 0, [], "missing"),
    ):
        baseline = service.parse_book_page(url=url, html_text=html)
        if label == "keywords" and service.HTMLParser is None:
            assert baseline.tags == [], (site, baseline)
            print(f"BASELINE {site}: legacy Modest import unavailable; keyword tags absent")
        backend = service.HTMLParser
        try:
            # Explicit, temporary compatibility oracle. The frozen production
            # module stays unchanged; compare intended keyword extraction too.
            service.HTMLParser = LexborHTMLParser
            parsed = service.parse_book_page(url=url, html_text=html)
        finally:
            service.HTMLParser = backend
        wanted = {
            "exists": bool(title), "title": title, "chapter_count": count,
            "tags": tags, "status": status,
        }
        actual = {
            "exists": parsed.exists, "title": parsed.cn_title, "chapter_count": parsed.chapter_count,
            "tags": parsed.tags, "status": parsed.status_text,
        }
        assert actual == wanted, (site, label, actual)
        if label != "keywords" or backend is not None:
            assert baseline == parsed, (site, label, baseline, parsed)
        cases.append({
            "op": "metadata", "layout": site, "name": label,
            "html": html, "expected": actual,
        })
    return cases


def pagination_cases(site):
    from full_cycle_app.sources.parsers.chapter_pipeline import (
        build_chapter_execution_plan, extract_chapter_page, next_chapter_page_url,
        final_chapter_validation,
    )
    from full_cycle_app.common.utils import normalize_text

    origin = "https://www.69shuba.com" if site == "69shuba" else f"https://{site}.com"
    url = f"{origin}/txt/123/9.html"
    second = f"{origin}/txt/123/9_2.html"
    title = "第九章 静夜"
    attr = 'class="txtnav"' if site == "69shuba" else 'id="txtcontent"'
    body1 = f'<h1>{title}</h1><div {attr}><p>第一段正文。</p></div>'
    body2 = f'<h1>{title}</h1><div {attr}><p>第二段正文。</p></div>'
    link = '<a id="next" href="/txt/123/9_2.html">下一页</a>'
    neighbour = '<a id="next" href="/txt/123/10.html">下一章</a>'
    plan = build_chapter_execution_plan(url)

    def row(page_url, html, status=200):
        return {"url": page_url, "html": html, "status": status}

    def case(name, pages, expected):
        return {
            "op": "pagination", "layout": site, "name": name, "url": url,
            "title": title, "pages": pages, "expected": expected,
        }

    def reference(pages):
        texts = []
        for i, page in enumerate(pages):
            parsed = extract_chapter_page(
                page["html"], page_url=page["url"], plan=plan, title_hint=title,
            )
            texts.append(parsed.text)
            nxt = next_chapter_page_url(
                page["html"], page_url=page["url"], plan=plan, logical_url=url,
                title_hint=title,
            )
            assert nxt == (pages[i + 1]["url"] if i + 1 < len(pages) else "")
        body = normalize_text("\n".join(texts))
        valid, warning = final_chapter_validation(
            body, title=title, page_url=pages[-1]["url"], plan=plan,
        )
        assert valid
        return {"title": title, "text": body, "warning": warning}

    single = [row(url, body1)]
    cases = [case("single", single, reference(single))]
    if site == "69shuba":
        both = [row(url, body1 + link), row(second, body2)]
        cases.append(case("same chapter continuation", both, reference(both)))
        cases.extend([
            case("missing continuation", both[:1], {"error": "missing_or_extra_page"}),
            case("wrong chapter", [both[0], row(url.replace("/9.", "/10."), body2)],
                 {"error": "unconfirmed_page"}),
            case("second page denied", [both[0], row(second, body2, 403)],
                 {"error": "unconfirmed_page"}),
            case("unconfirmed link", [row(url, body1 + '<a id="next" href="/txt/124/9_2.html">下一页</a>')],
                 {"error": "unconfirmed_continuation"}),
            case("explicit next chapter", [row(url, body1 + neighbour)], reference(single)),
            {**case("second page alone", [row(second, body2)], {"error": "missing_first_page"}),
             "url": second},
        ])
    else:
        pages = [row(url, body1 + neighbour)]
        cases.append(case("single despite next chapter", pages, reference(pages)))
        cases.append(case("reject extra page", [pages[0], row(second, body2)],
                          {"error": "unexpected_page"}))
    return cases


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", type=Path, required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT / "src"))
    from full_cycle_app.sources.parsers.site_runtime import get_site_runtime

    cases = []
    for site in SITES:
        runtime = get_site_runtime(site + ".com")
        origin = "https://www.69shuba.com" if site == "69shuba" else f"https://{site}.com"
        base = runtime.profile.format_toc_url("123")
        for label, ids in (("ordered", (9, 2, 9)), ("repeat-title", (1, 3, 5))):
            html = "<ul>" + "".join(
                f'<li data-num="{i}"><a href="/txt/123/{i}.html">同名章節</a></li>'
                for i in ids
            ) + "</ul>"
            oracle = runtime.extract_toc_entries(html, base_url=base, book_id="123")
            expected = [{"title": "同名章節", "url": f"{origin}/txt/123/{i}.html"}
                        for i in dict.fromkeys(ids)]
            assert oracle == expected, (site, label, oracle)
            cases.append({"layout": site, "name": label, "html": html,
                          "expected": {"entries": oracle}})
        cases.extend(metadata_cases(runtime, site))
        cases.extend(pagination_cases(site))
        for label, html, error in (
            ("other-book", '<li data-num="1"><a href="/txt/124/1.html">Other</a></li>', "ForeignChapter"),
            ("conflict", '<li data-num="1"><a href="/txt/123/1.html">A</a><a href="/txt/123/1.html">B</a></li>', "ConflictingTitle"),
            ("denied", '<title>Access verification required</title>', "Verification"),
            ("empty", "<p>No chapters</p>", "Empty"),
        ):
            cases.append({"layout": site, "name": label, "html": html,
                          "expected": {"error": error}})
    process = subprocess.run(
        [str(args.binary.resolve())],
        input="".join(json.dumps(case, ensure_ascii=False) + "\n" for case in cases),
        text=True, encoding="utf-8", check=True, timeout=30,
    )
    counts = {op: sum(case.get("op", "toc") == op for case in cases)
              for op in ("toc", "metadata", "pagination")}
    print(f"PASS {len(cases)} offline observations: {counts}")


if __name__ == "__main__":
    main()
