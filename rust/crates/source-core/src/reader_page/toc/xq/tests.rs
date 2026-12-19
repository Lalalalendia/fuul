use super::{continuation, xq_logical_chapter, XqCatalog, HOST};

#[test]
fn catalogue_walks_all_pages_preserves_notices_and_query() {
    let mut scan = XqCatalog::new("42").unwrap();
    let first = scan.next_url().unwrap();
    scan.observe(
        &first,
        concat!(
            "<ul class='list_xm'><li><a href='/read/42/a001.html'>First</a></li>",
            "<li><a href='/read/42/notice-02.html'>Notice</a></li></ul>",
            "<select><option value='/Shtml42.html'>1</option>",
            "<option value='/Shtml42_2.html'>2</option></select>"
        ),
    )
    .unwrap();
    let second = scan.next_url().unwrap();
    assert_eq!(second, format!("{HOST}/Shtml42_2.html"));
    scan.observe(
        &second,
        concat!(
            "<ul class='list_xm'><li><a href='/read/42/notice-02.html'>Notice</a></li>",
            "<li><a href='/read/42/8f93.html?from=toc'>Second</a></li></ul>",
            "<a href='/Shtml42_2.html'>下一页</a>"
        ),
    )
    .unwrap();
    let rows = scan.finish().unwrap();
    assert_eq!(rows.len(), 3);
    assert_eq!(rows[1].title, "Notice");
    assert!(rows[2].url.ends_with("?from=toc"));
}

#[test]
fn rejects_partial_catalog_and_unscoped_or_foreign_links() {
    let mut scan = XqCatalog::new("42").unwrap();
    let url = scan.next_url().unwrap();
    assert!(scan
        .observe(
            &url,
            "<ul class='list_xm'><a href='/read/43/c1.html'>Wrong</a></ul>"
        )
        .is_err());
    scan.observe(&url, "<ul class='list_xm'><a href='/read/42/c1.html'>One</a></ul><a href='/Shtml42_2.html'>下一页</a>").unwrap();
    assert!(scan.finish().is_err());
    for href in [
        "/read/43/c1.html",
        "/r/one.html",
        "/read/42/c1_2.html",
        "/read/42/c1.html?x=%2e",
        "/read/42/../c1.html",
    ] {
        assert!(!xq_logical_chapter("42", &format!("{HOST}{href}")));
    }
}

#[test]
fn physical_continuation_must_keep_exact_chapter_and_page() {
    let first = format!("{HOST}/read/42/c1.html?from=toc");
    let body = "<p>(第1/2页)</p><a href='/read/42/c1_2.html'>下一页</a>";
    assert_eq!(
        continuation(&first, body).unwrap(),
        Some(format!("{HOST}/read/42/c1_2.html"))
    );
    assert!(continuation(&first, "<p>(第1/2页)</p>").is_err());
    assert!(continuation(&first, "<a href='/read/42/c2.html'>下一页</a>").is_err());
    assert!(continuation(
        &first,
        "<a href='https://evil.test/read/42/c1_2.html'>下一页</a>"
    )
    .is_err());
    assert_eq!(
        continuation(&first, "<a href='/read/42/c2.html'>下一章</a>").unwrap(),
        None
    );
}

#[test]
fn chapter_text_retains_prose_and_rejects_mismatched_title() {
    let prose = "正常正文，最新消息仍然值得关注。".repeat(12);
    let html = format!("<h1>第一章</h1><div id='novelcontent'>第一章<br>{prose}<br>最新网址：请记住本站阅读地址<br>（本章未完，请点击下一页继续阅读）<br>(第1/2页)<br>加入书签</div>");
    let page = crate::reader_page::parse("xqishuta", &html, "第一章").unwrap();
    assert_eq!(page.text, prose);
    assert!(crate::reader_page::parse("xqishuta", &html, "第二章").is_err());
}
