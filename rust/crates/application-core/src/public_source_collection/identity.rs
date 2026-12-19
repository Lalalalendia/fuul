//! Only exact source-book routes of supported original layouts are admitted.
use fuul_source_core::profile_reader::{profile, ProfileBook};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

#[derive(Clone, Debug)]
pub struct Book {
    layout: &'static str,
    host: &'static str,
    id: String,
    profile: Option<ProfileBook>,
}

fn digits(value: &str) -> bool {
    !value.is_empty() && value.len() <= 20 && value.bytes().all(|b| b.is_ascii_digit())
}

fn slug(value: &str) -> bool {
    !value.is_empty()
        && value.len() <= 128
        && value
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_'))
}

fn chapter_file(layout: &str, id: &str) -> bool {
    if layout == "quanben" {
        return slug(id)
            && !["xiaoshuo", "index", "list", "catalog", "catalogue"]
                .iter()
                .any(|reserved| id.eq_ignore_ascii_case(reserved));
    }
    digits(id)
}

fn book_id<'a>(layout: &str, path: &'a str) -> Result<&'a str> {
    let path_without_slash = path.strip_suffix('/').unwrap_or(path);
    let id = match layout {
        "twbook" | "timotxt" => path_without_slash
            .strip_suffix("/dir")
            .unwrap_or(path_without_slash),
        "quanben" => path_without_slash
            .strip_suffix("/xiaoshuo.html")
            .unwrap_or(path_without_slash),
        "greatlyname" | "ffxs8" => path_without_slash
            .strip_suffix(".html")
            .ok_or("unsupported book path")?,
        "qidiy" | "ixdzs" | "ixdzs8" | "nana" | "fictionzone" => path_without_slash,
        "ttks" => path_without_slash
            .strip_suffix("/index.html")
            .unwrap_or(path_without_slash),
        _ => path
            .strip_suffix("/index.html")
            .or_else(|| path.strip_suffix(".html"))
            .or_else(|| path.strip_suffix(".htm"))
            .unwrap_or(path_without_slash),
    };
    let valid = match layout {
        "quanben" | "ttks" => slug(id),
        "fictionzone" => {
            slug(id)
                && id
                    .bytes()
                    .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == b'-')
        }
        "nana" => id.strip_prefix("xs").is_some_and(digits),
        _ => digits(id),
    };
    if !valid {
        return Err("unsupported book path".into());
    }
    Ok(id)
}

fn valid_dynamic_chapter(id: &str, url: &str) -> bool {
    url.ends_with(".html")
        && id
            .parse::<usize>()
            .is_ok_and(|n| n > 0 && n <= 5000 && n.to_string() == id)
}

fn layout_host(domain: &str) -> Result<(&'static str, &'static str)> {
    Ok(match domain {
        "69shuba.com" | "www.69shuba.com" => ("69shuba", "https://www.69shuba.com"),
        "101kanshu.com" | "www.101kanshu.com" => ("101kanshu", "https://101kanshu.com"),
        "101kks.com" | "www.101kks.com" => ("101kks", "https://101kks.com"),
        "twkan.com" | "www.twkan.com" => ("twkan", "https://twkan.com"),
        "twbook.cc" | "www.twbook.cc" => ("twbook", "https://www.twbook.cc"),
        "greatlyname.com" | "www.greatlyname.com" => ("greatlyname", "https://www.greatlyname.com"),
        "qidiy.com" | "www.qidiy.com" => ("qidiy", "https://www.qidiy.com"),
        "ixdzs.tw" | "www.ixdzs.tw" => ("ixdzs", "https://ixdzs.tw"),
        "ixdzs8.com" | "www.ixdzs8.com" => ("ixdzs8", "https://ixdzs8.com"),
        "timotxt.com" | "www.timotxt.com" => ("timotxt", "https://www.timotxt.com"),
        "nana00.com" | "www.nana00.com" => ("nana", "https://www.nana00.com"),
        "ttks.tw" | "www.ttks.tw" => ("ttks", "https://ttks.tw"),
        "ffxs8.com" | "www.ffxs8.com" => ("ffxs8", "https://www.ffxs8.com"),
        "fictionzone.net" | "www.fictionzone.net" => ("fictionzone", "https://fictionzone.net"),
        "xqishuta.net" | "www.xqishuta.net" | "m.xqishuta.net" => {
            ("xqishuta", "https://m.xqishuta.net")
        }
        "quanben-xiaoshuo.com" | "www.quanben-xiaoshuo.com" => {
            ("quanben", "https://quanben-xiaoshuo.com")
        }
        _ => return Err("unsupported public source domain".into()),
    })
}

impl Book {
    pub fn parse(domain: &str, url: &str) -> Result<Self> {
        if let Some(spec) = profile(domain) {
            let book = ProfileBook::parse(url)?;
            if book.domain() != spec.domain {
                return Err("public profile domain changed".into());
            }
            return Ok(Self {
                layout: spec.domain,
                host: spec.origin,
                id: book.id().to_owned(),
                profile: Some(book),
            });
        }
        let (layout, host) = layout_host(domain)?;
        if layout == "xqishuta" {
            return Self::parse_xq(url, host);
        }
        let alternate = if let Some(bare) = host.strip_prefix("https://www.") {
            format!("https://{bare}")
        } else {
            format!(
                "https://www.{}",
                host.strip_prefix("https://").ok_or("invalid origin")?
            )
        };
        let path = url
            .strip_prefix(host)
            .or_else(|| url.strip_prefix(alternate.as_str()))
            .and_then(|path| {
                path.strip_prefix(match layout {
                    "twbook" | "timotxt" | "nana" => "/",
                    "ttks" => "/novel/chapters/",
                    "ffxs8" => "/trxs/",
                    "fictionzone" => "/novel/",
                    "quanben" => "/n/",
                    "greatlyname" => "/shu/",
                    "ixdzs" | "ixdzs8" => "/read/",
                    _ => "/book/",
                })
            })
            .ok_or("invalid exact source book URL")?;
        let id = book_id(layout, path)?;
        Ok(Self {
            layout,
            host,
            id: id.into(),
            profile: None,
        })
    }

    fn parse_xq(url: &str, host: &'static str) -> Result<Self> {
        let id = [host, "https://xqishuta.net", "https://www.xqishuta.net"]
            .iter()
            .find_map(|prefix| url.strip_prefix(*prefix))
            .and_then(|path| path.strip_prefix("/Shtml"))
            .and_then(|path| path.strip_suffix('/').unwrap_or(path).strip_suffix(".html"))
            .filter(|id| digits(id))
            .ok_or("invalid exact Xqishuta book URL")?;
        Ok(Self {
            layout: "xqishuta",
            host,
            id: id.into(),
            profile: None,
        })
    }

    pub(super) fn profile_book(&self) -> Option<&ProfileBook> {
        self.profile.as_ref()
    }

    pub fn layout(&self) -> &'static str {
        self.layout
    }
    pub fn id(&self) -> &str {
        &self.id
    }

    pub fn is_dynamic(&self) -> bool {
        matches!(self.layout, "ixdzs" | "ixdzs8" | "fictionzone")
            || self.profile.as_ref().is_some_and(ProfileBook::browser_only)
    }

    pub fn requires_manual_collection(&self) -> bool {
        self.is_dynamic() || self.layout == "ffxs8" || self.profile.is_some()
    }

    pub fn toc_url(&self) -> String {
        if let Some(book) = &self.profile {
            return book.url();
        }
        match self.layout {
            "69shuba" => format!("{}/book/{}/", self.host, self.id),
            "twbook" | "timotxt" => format!("{}/{}/dir", self.host, self.id),
            "nana" => format!("{}/{}/", self.host, self.id),
            "ttks" => format!("{}/novel/chapters/{}/index.html", self.host, self.id),
            "quanben" => format!("{}/n/{}/xiaoshuo.html", self.host, self.id),
            "greatlyname" => format!("{}/shu/{}.html", self.host, self.id),
            "ffxs8" => format!("{}/trxs/{}.html", self.host, self.id),
            "fictionzone" => format!("{}/novel/{}", self.host, self.id),
            "xqishuta" => format!("{}/Shtml{}.html", self.host, self.id),
            "qidiy" => format!("{}/book/{}/", self.host, self.id),
            "ixdzs" | "ixdzs8" => format!("{}/read/{}/", self.host, self.id),
            _ => format!("{}/ajax_novels/chapterlist/{}.html", self.host, self.id),
        }
    }

    pub fn check_chapter(&self, url: &str) -> Result<()> {
        if let Some(book) = &self.profile {
            return if book.logical(url) {
                Ok(())
            } else {
                Err("unconfirmed profile logical chapter".into())
            };
        }
        if self.layout == "xqishuta" {
            if !fuul_source_core::reader_page::xq_logical_chapter(&self.id, url) {
                return Err("unconfirmed Xqishuta logical chapter".into());
            }
            return Ok(());
        }
        if self.layout == "fictionzone" {
            let prefix = format!("{}/novel/{}/", self.host, self.id);
            let id = url
                .strip_prefix(prefix.as_str())
                .ok_or("chapter outside exact selected novel")?;
            if !digits(id) || id.starts_with('0') {
                return Err("invalid FictionZone chapter ID".into());
            }
            return Ok(());
        }
        if self.layout == "ffxs8" {
            fuul_source_core::reader_page::EbookChapter::parse(&self.id, url)?;
            return Ok(());
        }
        self.check_static_chapter(url)
    }

    fn check_static_chapter(&self, url: &str) -> Result<()> {
        let prefix = match self.layout {
            "twbook" | "timotxt" | "nana" => format!("{}/{}/", self.host, self.id),
            "ttks" => format!("{}/novel/chapters/{}/", self.host, self.id),
            "quanben" => format!("{}/n/{}/", self.host, self.id),
            "greatlyname" => format!("{}/shu/{}/", self.host, self.id),
            "qidiy" => format!("{}/book/{}/", self.host, self.id),
            "ixdzs" | "ixdzs8" => format!("{}/read/{}/p", self.host, self.id),
            _ => format!("{}/txt/{}/", self.host, self.id),
        };
        let id = url
            .strip_prefix(prefix.as_str())
            .and_then(|file| {
                file.strip_suffix(".html")
                    .or_else(|| file.strip_suffix(".htm"))
            })
            .filter(|id| chapter_file(self.layout, id))
            .ok_or("chapter outside exact selected book")?;
        if matches!(self.layout, "timotxt" | "quanben" | "nana" | "ttks") && !url.ends_with(".html")
        {
            return Err("invalid static chapter extension".into());
        }
        if self.is_dynamic() && !valid_dynamic_chapter(id, url) {
            return Err("invalid dynamic chapter identity".into());
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn restored_books_have_exact_toc_and_chapter_routes() {
        let kan = Book::parse("twkan.com", "https://www.twkan.com/book/123.html").unwrap();
        assert_eq!(
            kan.toc_url(),
            "https://twkan.com/ajax_novels/chapterlist/123.html"
        );
        assert!(kan
            .check_chapter("https://twkan.com/txt/123/2.html")
            .is_ok());
        let twbook = Book::parse("twbook.cc", "https://twbook.cc/123/dir").unwrap();
        assert_eq!(twbook.toc_url(), "https://www.twbook.cc/123/dir");
        assert!(twbook
            .check_chapter("https://www.twbook.cc/123/2.html")
            .is_ok());
        assert!(twbook
            .check_chapter("https://www.twbook.cc/124/2.html")
            .is_err());
        assert!(Book::parse("twbook.cc", "https://twbook.cc/123/2.html").is_err());
        assert!(Book::parse("twkan.com", "https://twkan.com.evil.test/book/123.html").is_err());
    }

    #[test]
    fn serial_sources_only_admit_logical_chapter_roots() {
        let great = Book::parse("greatlyname.com", "https://greatlyname.com/shu/42.html").unwrap();
        assert_eq!(great.toc_url(), "https://www.greatlyname.com/shu/42.html");
        assert!(great
            .check_chapter("https://www.greatlyname.com/shu/42/7.html")
            .is_ok());
        assert!(great
            .check_chapter("https://www.greatlyname.com/shu/42/7_2.html")
            .is_err());
        let qi = Book::parse("qidiy.com", "https://www.qidiy.com/book/42/").unwrap();
        assert_eq!(qi.toc_url(), "https://www.qidiy.com/book/42/");
        assert!(qi
            .check_chapter("https://www.qidiy.com/book/42/7.html")
            .is_ok());
        assert!(qi
            .check_chapter("https://www.qidiy.com/book/42/7/2.html")
            .is_err());
    }

    #[test]
    fn dynamic_books_require_exact_book_and_chapter_identity() {
        for (domain, host) in [
            ("ixdzs.tw", "https://ixdzs.tw"),
            ("ixdzs8.com", "https://ixdzs8.com"),
        ] {
            let book = Book::parse(domain, &format!("{host}/read/42/")).unwrap();
            assert!(book.is_dynamic());
            assert!(book
                .check_chapter(&format!("{host}/read/42/p1.html"))
                .is_ok());
            assert!(book
                .check_chapter(&format!("{host}/read/43/p1.html"))
                .is_err());
            assert!(book
                .check_chapter(&format!("{host}/read/42/p0.html"))
                .is_err());
            assert!(book
                .check_chapter(&format!("{host}/read/42/p1_2.html"))
                .is_err());
            assert!(Book::parse(domain, &format!("{host}/read/42/p1.html")).is_err());
        }
    }

    #[test]
    fn directory_sources_bind_exact_numeric_or_slug_identity() {
        let timo = Book::parse("timotxt.com", "https://timotxt.com/42/dir").unwrap();
        assert_eq!(timo.toc_url(), "https://www.timotxt.com/42/dir");
        assert!(timo
            .check_chapter("https://www.timotxt.com/42/9.html")
            .is_ok());
        assert!(timo
            .check_chapter("https://www.timotxt.com/43/9.html")
            .is_err());
        let q = Book::parse(
            "quanben-xiaoshuo.com",
            "https://quanben-xiaoshuo.com/n/a-book/xiaoshuo.html",
        )
        .unwrap();
        assert_eq!(q.id(), "a-book");
        assert_eq!(
            q.toc_url(),
            "https://quanben-xiaoshuo.com/n/a-book/xiaoshuo.html"
        );
        assert!(q
            .check_chapter("https://quanben-xiaoshuo.com/n/a-book/extra_1.html")
            .is_ok());
        for url in [
            "https://quanben-xiaoshuo.com/n/a-book/xiaoshuo.html",
            "https://quanben-xiaoshuo.com/n/a-book/INDEX.html",
            "https://quanben-xiaoshuo.com/n/other/1.html",
            "https://quanben-xiaoshuo.com/n/a-book/%2e%2e.html",
            "https://quanben-xiaoshuo.com/n/a-book/1.html?x=1",
        ] {
            assert!(q.check_chapter(url).is_err());
        }
    }

    #[test]
    fn nana_and_ttks_bind_logical_chapters_only() {
        let nana = Book::parse("nana00.com", "https://nana00.com/xs42/").unwrap();
        assert_eq!(nana.toc_url(), "https://www.nana00.com/xs42/");
        assert!(nana
            .check_chapter("https://www.nana00.com/xs42/7.html")
            .is_ok());
        assert!(nana
            .check_chapter("https://www.nana00.com/xs42/7_2.html")
            .is_err());
        assert!(Book::parse("nana00.com", "https://nana00.com/42/").is_err());
        let ttks = Book::parse("ttks.tw", "https://ttks.tw/novel/chapters/a-book/").unwrap();
        assert_eq!(
            ttks.toc_url(),
            "https://ttks.tw/novel/chapters/a-book/index.html"
        );
        assert!(ttks
            .check_chapter("https://ttks.tw/novel/chapters/a-book/7.html")
            .is_ok());
        assert!(ttks
            .check_chapter("https://ttks.tw/novel/chapters/other/7.html")
            .is_err());
        assert!(ttks
            .check_chapter("https://ttks.tw/novel/chapters/a-book/index.html")
            .is_err());
    }

    #[test]
    fn ffxs8_admits_only_reviewed_logical_chapter_urls() {
        let book = Book::parse("ffxs8.com", "https://ffxs8.com/trxs/42.html").unwrap();
        assert_eq!(book.toc_url(), "https://www.ffxs8.com/trxs/42.html");
        assert!(book.requires_manual_collection());
        assert!(!book.is_dynamic());
        assert!(book
            .check_chapter("https://www.ffxs8.com/trxs/42/2.html?fc_chapter=3&fc_end=4")
            .is_ok());
        assert!(book
            .check_chapter("https://www.ffxs8.com/trxs/42/2.html")
            .is_err());
        assert!(book
            .check_chapter("https://www.ffxs8.com/trxs/43/2.html?fc_chapter=3&fc_end=4")
            .is_err());
    }

    #[test]
    fn fictionzone_only_admits_exact_browser_novel_and_chapter() {
        let book =
            Book::parse("fictionzone.net", "https://fictionzone.net/novel/test-book").unwrap();
        assert_eq!(book.toc_url(), "https://fictionzone.net/novel/test-book");
        assert!(book.is_dynamic());
        assert!(book.requires_manual_collection());
        assert!(book
            .check_chapter("https://fictionzone.net/novel/test-book/5266905")
            .is_ok());
        for url in [
            "https://fictionzone.net/novel/other/5266905",
            "https://fictionzone.net/novel/test-book/5266905?preview=1",
            "https://fictionzone.net/novel/test-book/0",
            "https://fictionzone.net.evil.test/novel/test-book/5266905",
        ] {
            assert!(book.check_chapter(url).is_err());
        }
    }

    #[test]
    fn xqishuta_mobile_alias_keeps_exact_book_and_opaque_chapter_id() {
        let book = Book::parse("xqishuta.net", "https://xqishuta.net/Shtml42.html").unwrap();
        assert_eq!(book.toc_url(), "https://m.xqishuta.net/Shtml42.html");
        assert!(book
            .check_chapter("https://m.xqishuta.net/read/42/a001.html?from=toc")
            .is_ok());
        assert!(book
            .check_chapter("https://m.xqishuta.net/read/42/a001_2.html")
            .is_err());
        assert!(book
            .check_chapter("https://m.xqishuta.net/read/43/a001.html")
            .is_err());
        assert!(Book::parse("m.xqishuta.net", "https://m.xqishuta.net/Shtml42.html").is_ok());
        assert!(Book::parse("m.xqishuta.net", "http://m.xqishuta.net/Shtml42.html").is_err());
        assert!(Book::parse("m.xqishuta.net", "https://m.xqishuta.net/Shtml42_2.html").is_err());
    }

    #[test]
    fn only_known_exact_book_and_chapter_paths() {
        let book = Book::parse("101kks.com", "https://101kks.com/book/123.html").unwrap();
        assert_eq!(
            book.toc_url(),
            "https://101kks.com/ajax_novels/chapterlist/123.html"
        );
        assert!(book
            .check_chapter("https://101kks.com/txt/123/9.html")
            .is_ok());
        assert_eq!(
            Book::parse("101kks.com", "https://101kks.com/book/123/index.html")
                .unwrap()
                .id(),
            "123"
        );
        for url in [
            "https://101kks.com.evil.test/book/123.html",
            "https://101kks.com/book/123.html?other=1",
            "http://101kks.com/book/123.html",
            "https://101kks.com/book/../123.html",
        ] {
            assert!(Book::parse("101kks.com", url).is_err());
        }
        assert!(book
            .check_chapter("https://101kks.com/txt/124/9.html")
            .is_err());
        assert!(book
            .check_chapter("https://101kks.com/txt/123/9_2.html")
            .is_err());
    }
}
