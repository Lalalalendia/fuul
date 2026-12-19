use super::{EbookCatalog, EbookChapter};

fn slice(lines: &[&str]) -> String {
    format!(
        "<div class='article'><div class='content'>{}</div></div>",
        lines.join("<br>")
    )
}

fn book(count: usize, slices: usize) -> String {
    let mut html = format!("<h1>Book (1-{count})</h1>");
    for n in 1..=slices {
        html.push_str(&format!("<a href='/trxs/42/{n}.html'>Section</a>"));
    }
    html
}

#[test]
fn logical_catalogue_preserves_shared_slices_and_excludes_neighbouring_text() {
    let mut scan = EbookCatalog::from_book("42", &book(3, 3)).unwrap();
    let pages = [
        slice(&["preface", "001章 First", "A1"]),
        slice(&["A2", "002章 Second", "B1", "003章 Third", "C1"]),
        slice(&["C2", "930", "正常正文 123", "587  normal text"]),
    ];
    let mut urls = Vec::new();
    for page in &pages {
        let url = scan.next_url().unwrap();
        scan.observe(&url, page).unwrap();
        urls.push(url);
    }
    let rows = scan.finish().unwrap();
    assert_eq!(rows.len(), 3);
    assert_ne!(rows[1].url, rows[2].url);
    assert!(rows[0].url.ends_with("?fc_chapter=1&fc_end=2"));
    assert!(rows[1].url.ends_with("?fc_chapter=2&fc_end=2"));
    assert!(rows[2].url.ends_with("?fc_chapter=3&fc_end=3"));
    let expected = ["A1\nA2", "B1", "C1\nC2\n正常正文 123\nnormal text"];
    for (row, want) in rows.iter().zip(expected) {
        let plan = EbookChapter::parse("42", &row.url).unwrap();
        let body = plan
            .physical_urls()
            .iter()
            .map(|url| {
                let i = urls.iter().position(|value| value == url).unwrap();
                plan.section_text(url, &pages[i], &row.title).unwrap()
            })
            .filter(|s| !s.is_empty())
            .collect::<Vec<_>>()
            .join("\n");
        assert_eq!(body, want);
    }
}

#[test]
fn incomplete_or_changed_ranges_fail_closed() {
    let bad = "<a href='/trxs/42/2.html'>Section</a>";
    assert!(EbookCatalog::from_book("42", bad).is_err());
    let mut scan = EbookCatalog::from_book("42", &book(2, 2)).unwrap();
    let first = scan.next_url().unwrap();
    assert!(scan
        .observe(&first, &slice(&["002章 Second", "text"]))
        .is_err());
    scan.observe(&first, &slice(&["001章 First", "text"]))
        .unwrap();
    assert!(scan.finish().is_err());
    for url in [
        "https://www.ffxs8.com/trxs/43/1.html?fc_chapter=1&fc_end=2",
        "https://www.ffxs8.com/trxs/42/1.html?fc_chapter=1&fc_end=65",
        "https://www.ffxs8.com/trxs/42/1.html?fc_chapter=1&fc_end=2&x=3",
        "https://www.ffxs8.com/trxs/42/1.html",
    ] {
        assert!(EbookChapter::parse("42", url).is_err());
    }
    let plan = EbookChapter::parse(
        "42",
        "https://www.ffxs8.com/trxs/42/1.html?fc_chapter=1&fc_end=2",
    )
    .unwrap();
    let urls = plan.physical_urls();
    assert!(plan
        .section_text(&urls[0], &slice(&["no heading"]), "第1章 First")
        .is_err());
    assert!(plan
        .section_text(
            &urls[0],
            &slice(&["001章 First", "002章 Second"]),
            "第1章 First"
        )
        .is_err());
    assert!(plan
        .section_text(&urls[1], "<title>Just a moment</title>", "第1章 First")
        .is_err());
}
