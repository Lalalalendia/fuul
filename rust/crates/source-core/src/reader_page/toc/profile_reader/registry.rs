//! Frozen legacy profiles: one table, no per-site parser implementations.
//! Routes missing from the frozen registry are admitted only with independent
//! public URL evidence. Empty routes remain offline candidates.
#[derive(Debug)]
pub struct Profile {
    pub domain: &'static str,
    pub origin: &'static str,
    pub prefix: &'static str,
    pub suffix: &'static str,
    pub titles: &'static [&'static str],
    pub bodies: &'static [&'static str],
    pub next: &'static [&'static str],
    pub pages: usize,
    pub minimum: usize,
    pub extended_ads: bool,
}

macro_rules! site {
    ($domain:literal,$origin:literal,$prefix:literal,$suffix:literal,
     $titles:expr,$bodies:expr,$next:expr,$pages:expr,$minimum:expr,$ads:expr) => {
        Profile {
            domain: $domain,
            origin: $origin,
            prefix: $prefix,
            suffix: $suffix,
            titles: $titles,
            bodies: $bodies,
            next: $next,
            pages: $pages,
            minimum: $minimum,
            extended_ads: $ads,
        }
    };
}

const COMMON_NEXT: &[&str] = &["a#next", "a.next"];
pub static PROFILES: &[Profile] = &[
    site!(
        "5scw.com",
        "https://5scw.com",
        "",
        "",
        &[".title1"],
        &["#content"],
        &["#next_url"],
        50,
        200,
        true
    ),
    site!(
        "banxianovel.com",
        "https://www.banxianovel.com",
        "/book/",
        ".html",
        &[".post-title"],
        &["#nr1"],
        &[".next"],
        1,
        200,
        true
    ),
    site!(
        "banxiatw.com",
        "https://www.banxiatw.com",
        "/banxia/",
        ".html",
        &[".style_h1"],
        &[".content"],
        &["#next_url"],
        2,
        200,
        false
    ),
    site!(
        "biquge.tw",
        "https://biquge.tw",
        "/book/",
        ".html",
        &["h1"],
        &["#chaptercontent"],
        &["#next_url"],
        2,
        600,
        false
    ),
    site!(
        "m.po18cg.com",
        "https://m.po18cg.com",
        "/novel/",
        ".html",
        &["#nr_title"],
        &["#nr1"],
        &["#pb_next"],
        1,
        200,
        true
    ),
    site!(
        "m.u9mm.com",
        "https://m.u9mm.com",
        "/novel/",
        ".html",
        &[".nr_title"],
        &["#nr1"],
        &["#pb_next"],
        20,
        200,
        true
    ),
    site!(
        "pinellianovel.com",
        "https://www.pinellianovel.com",
        "/books/",
        ".html",
        &[".style_h1"],
        &[".content"],
        &["#next_url"],
        2,
        200,
        true
    ),
    site!(
        "quanben5.com",
        "https://quanben5.com",
        "/n/",
        "/",
        &[".title1"],
        &["#content"],
        &[".page_next"],
        20,
        200,
        true
    ),
    site!(
        "seyuwen.com",
        "https://seyuwen.com",
        "/book/",
        "/",
        &["h1", ".h1title"],
        &[".clear.contentbox"],
        COMMON_NEXT,
        20,
        200,
        true
    ),
    site!(
        "shubaowb.com",
        "https://shubaowb.com",
        "/novel/",
        "/dir/1.html",
        &["h1.hide720", "h1", ".chapter-title", ".title", ".title1"],
        &[
            ".txtnav",
            "#txtcontent",
            ".content",
            ".page-content",
            ".con",
            "#chaptercontent"
        ],
        &["a#next", "a.next", "#pb_next"],
        2,
        200,
        true
    ),
    site!(
        "sudugu.org",
        "https://www.sudugu.org",
        "/",
        "/",
        &["h1"],
        &[".con"],
        &["span:nth-of-type(2)"],
        4,
        600,
        false
    ),
    site!(
        "westnovel.com",
        "https://www.westnovel.com",
        "/dd/",
        "/",
        &["h1"],
        &["#mlfy_main_text"],
        &["a[href*=\"showinfo\"]"],
        20,
        200,
        true
    ),
    site!(
        "wodeshucheng.net",
        "https://wodeshucheng.net",
        "",
        "",
        &[".title"],
        &[".content"],
        &["#next_url"],
        20,
        200,
        true
    ),
    site!(
        "wtr-lab.com",
        "https://wtr-lab.com",
        "/en/novel/",
        "",
        &[".chapter-title"],
        &[
            ".txtnav",
            "#txtcontent",
            ".content",
            ".page-content",
            ".con"
        ],
        COMMON_NEXT,
        2,
        200,
        true
    ),
    site!(
        "xxbiqu.com",
        "https://xxbiqu.com",
        "/book/",
        "/",
        &["h1"],
        &[".read-content"],
        &[".nextpage", "a#next", "a.next", "#next_url"],
        20,
        200,
        true
    ),
];

pub fn profile(domain: &str) -> Option<&'static Profile> {
    let domain = domain.strip_prefix("www.").unwrap_or(domain);
    PROFILES.iter().find(|p| p.domain == domain)
}
