use super::{catalog, continuation, parse_body, profile, ProfileBook, PROFILES};

fn element(selector: &str, body: &str) -> String {
    let end = selector.find(['.', '#']).unwrap_or(selector.len());
    let name = if end == 0 { "div" } else { &selector[..end] };
    let rest = &selector[end..];
    let attrs = if let Some(id) = rest.strip_prefix('#') {
        format!(" id='{id}'")
    } else if rest.starts_with('.') {
        format!(" class='{}'", rest[1..].replace('.', " "))
    } else {
        String::new()
    };
    format!("<{name}{attrs}>{body}</{name}>")
}

#[test]
fn all_fifteen_profiles_extract_their_legacy_title_and_body() {
    assert_eq!(PROFILES.len(), 15);
    let prose = "正常正文，保留原始文字。".repeat(12);
    for p in PROFILES {
        let html = format!(
            "{}{}",
            element(p.titles[0], "第一章"),
            element(
                p.bodies[0],
                &format!("<p>{prose}</p><div class='ads'>广告</div>")
            )
        );
        let page = parse_body(p, &html, "第一章").unwrap_or_else(|e| panic!("{}: {e}", p.domain));
        assert_eq!(page.text, prose, "{}", p.domain);
        assert!(parse_body(p, &html, "第二章").is_err());
    }
}

#[test]
fn only_confirmed_routes_are_network_candidates() {
    let mut bound = 0;
    for p in PROFILES {
        let raw = format!("{}{}42{}", p.origin, p.prefix, p.suffix);
        let result = ProfileBook::parse(&raw);
        if p.prefix.is_empty() {
            assert!(result.is_err());
            continue;
        }
        let b = result.unwrap();
        bound += 1;
        assert_eq!(b.id(), "42");
        assert_eq!(b.domain(), p.domain);
        let directory = b.directory();
        assert!(b.logical(&format!("{}{directory}7.html", p.origin)));
        assert!(!b.logical(&format!("{}{}43/7.html", p.origin, p.prefix)));
        assert!(!b.logical(&format!("{}{directory}7_2.html", p.origin)));
    }
    assert_eq!(bound, 13);
}

#[test]
fn catalogue_and_pages_require_exact_scope_and_positive_completion() {
    let b = ProfileBook::parse("https://biquge.tw/book/42.html").unwrap();
    let html = "<ul id='allchapter'><li><a href='/book/42/7.html'>第一章</a></li><li><a href='/book/42/9.html'>作者通知</a></li></ul>";
    assert_eq!(catalog(&b, html).unwrap().len(), 2);
    assert!(catalog(&b, &format!("{html}<a id='loadmore'>更多</a>")).is_err());
    assert!(catalog(&b, &html.replace("/42/9", "/43/9")).is_err());
    let url = "https://biquge.tw/book/42/7.html";
    let next = "<p>(第1/2页)</p><a id='next_url' href='/book/42/7_2.html'>下一頁</a>";
    assert_eq!(
        continuation(&b, url, next).unwrap().as_deref(),
        Some("https://biquge.tw/book/42/7_2.html")
    );
    assert!(continuation(&b, url, &next.replace("7_2", "8")).is_err());
    assert!(continuation(&b, url, "<p>(第1/2页)</p>").is_err());
    assert!(continuation(
        &b,
        url,
        "<a href='https://evil.example/7_2.html'>下一頁</a>"
    )
    .is_err());
    assert_eq!(
        continuation(&b, url, "<a id='next_url' href='8.html'>下一章</a>").unwrap(),
        None
    );
    assert!(profile("unknown.test").is_none());
}

#[test]
fn shuba_walks_only_complete_advertised_directory_pages() {
    use super::ShubaCatalog;
    let book = ProfileBook::parse("https://shubaowb.com/novel/42/dir/1.html").unwrap();
    let pager = "<select><option value='1'>1</option><option value='2'>2</option></select>";
    let first = format!("{pager}<a href='../1.html'>One</a><a href='/novel/42/2.html'>Two</a>");
    let second =
        format!("{pager}<a href='../3.html'>Three</a><a href='/novel/43/4.html'>Foreign</a>");
    let mut scan = ShubaCatalog::new(&book, &first).unwrap();
    let next = scan.next_url().unwrap();
    assert_eq!(next, "https://shubaowb.com/novel/42/dir/2.html");
    scan.observe(&next, &second).unwrap();
    let rows = scan.finish().unwrap();
    assert_eq!(rows.len(), 3);
    assert_eq!(rows[2].title, "Three");
    assert!(ShubaCatalog::new(&book, &first).unwrap().finish().is_err());
    let mut scan = ShubaCatalog::new(&book, &first).unwrap();
    assert!(scan
        .observe(&next, &second.replace("3.html", "4.html"))
        .is_err());
    assert!(ShubaCatalog::new(&book, &first.replace("value='2'", "value='3'")).is_err());
}

#[test]
fn sudugu_requires_paged_catalogue_and_same_chapter_dash_parts() {
    use super::SuduguCatalog;
    let book = ProfileBook::parse("https://www.sudugu.org/42/").unwrap();
    let first = concat!(
        "<a href='/42/8.html'>Latest</a><h2>全文目录</h2>",
        "<a href='/42/7.html'>One</a><a href='/42/p-2.html'>下一页</a>"
    );
    let last = "<a href='/42/8.html'>Latest</a><h2>全文目录</h2><a href='/42/8.html'>Two</a>";
    let mut scan = SuduguCatalog::new(&book, first).unwrap();
    let next = scan.next_url().unwrap();
    assert_eq!(next, "https://www.sudugu.org/42/p-2.html");
    scan.observe(&next, last).unwrap();
    assert_eq!(scan.finish().unwrap().len(), 2);
    assert!(SuduguCatalog::new(&book, first).unwrap().finish().is_err());
    let url = "https://www.sudugu.org/42/7.html";
    assert!(!book.logical("https://www.sudugu.org/42/7-2.html"));
    assert_eq!(
        continuation(&book, url, "<a href='7-2.html'>下一页</a>")
            .unwrap()
            .as_deref(),
        Some("https://www.sudugu.org/42/7-2.html")
    );
    assert!(continuation(&book, url, "<a href='8-2.html'>下一页</a>").is_err());
}

#[test]
fn banxia_routes_and_browser_snapshots_are_exact_and_fail_closed() {
    use super::{banxia_catalog, banxia_chapter};
    use serde_json::json;
    for (book_url, chapter_url, other_url) in [
        (
            "https://www.banxianovel.com/book/42.html",
            "https://www.banxianovel.com/read/42/718.html",
            "https://www.banxianovel.com/read/43/718.html",
        ),
        (
            "https://www.banxiatw.com/banxia/42.html",
            "https://www.banxiatw.com/banxiachapter/42/718.html",
            "https://www.banxiatw.com/banxiachapter/43/718.html",
        ),
    ] {
        let b = ProfileBook::parse(book_url).unwrap();
        assert!(b.browser_only());
        assert!(b.logical(chapter_url));
        assert!(!b.logical(other_url));
        assert!(ProfileBook::parse(chapter_url).is_err());
        let mut snapshot = json!({"blocked":false,"restricted":false,"ready":true,
            "complete":true,"count":1,"rows":[{"url":chapter_url,"title":"第一章"}]});
        assert_eq!(banxia_catalog(&b, &snapshot).unwrap().len(), 1);
        snapshot["count"] = json!(2);
        assert!(banxia_catalog(&b, &snapshot).is_err());
        snapshot["count"] = json!(1);
        snapshot["rows"][0]["url"] = json!(other_url);
        assert!(banxia_catalog(&b, &snapshot).is_err());
    }
    let prose = "正文保持原有内容。".repeat(12);
    let mut snapshot = json!({"blocked":false,"restricted":false,"ready":true,
        "complete":true,"normal_order":true,"title":"第一章","text":prose});
    assert_eq!(banxia_chapter(&snapshot, "第一章").unwrap().text, prose);
    snapshot["normal_order"] = json!(false);
    assert!(banxia_chapter(&snapshot, "第一章").is_err());
    snapshot["normal_order"] = json!(true);
    snapshot["title"] = json!("第一章（1）");
    assert!(banxia_chapter(&snapshot, "第一章").is_err());
    snapshot["title"] = json!("第一章");
    snapshot["text"] = json!(format!("{prose}\n本章未完"));
    assert!(banxia_chapter(&snapshot, "第一章").is_err());
}
