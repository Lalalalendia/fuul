//! Explicit opt-in, read-only pilot for a single authorized public chapter.
//! No working profile, automatic challenge handling, bulk loop, or DB write.
use super::{process::PipeProcess, source::ChapterRead, source::SourceLayout};
use fuul_source_core::reader_page::{assemble, next_physical_page};
use serde_json::Value;
use std::{path::Path, time::Duration};

type Result<T> = std::result::Result<T, String>;

fn digits(value: &str) -> bool {
    !value.is_empty() && value.len() <= 20 && value.bytes().all(|b| b.is_ascii_digit())
}

fn layout_for(url: &str) -> Result<SourceLayout> {
    let (layout, path) = [
        (SourceLayout::Shuba, "https://www.69shuba.com/txt/"),
        (SourceLayout::Kanshu101, "https://101kanshu.com/txt/"),
        (SourceLayout::Kks101, "https://101kks.com/txt/"),
    ]
    .into_iter()
    .find_map(|(layout, prefix)| url.strip_prefix(prefix).map(|path| (layout, path)))
    .ok_or("unsupported public chapter origin")?;
    let (book, file) = path.split_once('/').ok_or("invalid chapter URL")?;
    let (chapter, extension) = file.rsplit_once('.').ok_or("invalid chapter URL")?;
    if !digits(book) || !digits(chapter) || !matches!(extension, "htm" | "html") {
        return Err("explicit first physical chapter URL required".into());
    }
    Ok(layout)
}

struct Snapshot {
    url: String,
    html: String,
}

enum Capture {
    Ready(Snapshot),
    Unavailable(ChapterRead),
}

fn decode(receipt: Value, url: &str) -> Result<Capture> {
    if receipt["protocol"] != 1
        || receipt["url"] != url
        || receipt["closed"] != true
        || receipt
            .as_object()
            .is_none_or(|obj| obj.len() != 6 || !obj.contains_key("html"))
    {
        return Err("reader pilot receipt not confirmed".into());
    }
    let status = receipt["status"].as_u64().ok_or("missing reader status")?;
    let outcome = receipt["outcome"]
        .as_str()
        .ok_or("missing reader outcome")?;
    if (status, outcome) == (200, "ready") {
        let html = receipt["html"]
            .as_str()
            .filter(|html| !html.trim().is_empty())
            .ok_or("missing confirmed snapshot")?;
        return Ok(Capture::Ready(Snapshot {
            url: url.to_owned(),
            html: html.to_owned(),
        }));
    }
    if receipt["html"].is_null()
        && matches!(
            (status, outcome),
            (200, "verification" | "empty" | "ambiguous" | "wrong_page")
                | (100..=199 | 201..=599, "denied")
        )
    {
        return Ok(Capture::Unavailable(ChapterRead::Unavailable {
            status,
            reason: outcome.to_owned(),
        }));
    }
    Err("unexpected reader pilot result".into())
}

fn capture(binary: &Path, url: &str, fixture: Option<&str>) -> Result<Capture> {
    let mut process = PipeProcess::launch_reader(binary, url, fixture)?;
    let receipt = process.read_for(Duration::from_secs(70))?;
    process.finish()?;
    decode(receipt, url)
}

fn unavailable(reason: &str) -> ChapterRead {
    ChapterRead::Unavailable {
        status: 200,
        reason: reason.to_owned(),
    }
}

fn read_chapter(
    binary: &Path,
    url: &str,
    title_hint: &str,
    fixture: Option<&str>,
) -> Result<ChapterRead> {
    let layout = layout_for(url)?;
    let first = match capture(binary, url, fixture)? {
        Capture::Ready(first) => first,
        Capture::Unavailable(reason) => return Ok(reason),
    };
    // A positive source parser result is required before considering even a
    // normal same-chapter continuation. Do not retry failed access.
    if let Err(error) = fuul_source_core::reader_page::parse(layout.name(), &first.html, title_hint)
    {
        return Ok(unavailable(error.reason()));
    }
    let next = match next_physical_page(layout.name(), url, &first.html) {
        Ok(value) => value,
        Err(reason) => return Ok(unavailable(reason)),
    };
    let second = if let Some(next) = next {
        match capture(binary, &next, fixture)? {
            Capture::Ready(page) => Some(page),
            Capture::Unavailable(reason) => return Ok(reason),
        }
    } else {
        None
    };
    let mut pages = vec![(first.url.as_str(), 200, first.html.as_str())];
    if let Some(second) = &second {
        pages.push((second.url.as_str(), 200, second.html.as_str()));
    }
    Ok(match assemble(layout.name(), url, title_hint, &pages) {
        Ok(page) => ChapterRead::Ready(page),
        Err(reason) => unavailable(reason),
    })
}

/// The caller must explicitly obtain permission to read the selected public
/// page and must not invoke this as a background or bulk-access fallback.
/// Launch on a dedicated synchronous worker. Each physical page uses a
/// disposable installed-Chrome context; existing account data is never opened.
pub fn read_public_chapter(binary: &Path, url: &str, title_hint: &str) -> Result<ChapterRead> {
    if tokio::runtime::Handle::try_current().is_ok() {
        return Err("run reader pilot on a dedicated synchronous worker".into());
    }
    read_chapter(binary, url, title_hint, None)
}

#[cfg(test)]
mod tests {
    use super::{decode, layout_for, read_chapter, Capture};
    use serde_json::json;
    use std::path::PathBuf;

    #[test]
    fn exact_public_chapter_scope_only() {
        assert!(layout_for("https://101kks.com/txt/123/9.html").is_ok());
        assert!(layout_for("https://www.69shuba.com/txt/123/9.htm").is_ok());
        for url in [
            "http://101kks.com/txt/123/9.html",
            "https://101kks.com.evil.test/txt/123/9.html",
            "https://101kks.com/txt/123/9.html?x=1",
            "https://101kks.com/txt/123/../9.html",
            "https://www.69shuba.com/txt/123/9_2.htm",
            "https://101kanshu.com/book/123.html",
            "https://101kks.com@other.test/txt/123/9.html",
        ] {
            assert!(layout_for(url).is_err(), "{url}");
        }
    }

    #[test]
    fn cannot_accept_unclosed_wrong_page_or_denied_html() {
        let url = "https://101kks.com/txt/123/9.html";
        let good = json!({
            "protocol":1,"url":url,"closed":true,"status":200,
            "outcome":"ready","html":"<p>fixture</p>"
        });
        assert!(matches!(decode(good.clone(), url), Ok(Capture::Ready(_))));
        for (field, value) in [
            ("closed", json!(false)),
            ("url", json!("wrong page")),
            ("status", json!(403)),
            ("html", json!(null)),
        ] {
            let mut receipt = good.clone();
            receipt[field] = value;
            assert!(decode(receipt, url).is_err(), "{field}");
        }
    }

    #[test]
    #[ignore = "requires installed Chrome and disposable loopback browser fixture"]
    fn playwright_reader_pilot_contract() {
        let worker = PathBuf::from(std::env::var_os("FUUL_FIXTURE_WORKER").unwrap());
        let origin = std::env::var("FUUL_FIXTURE_ORIGIN").unwrap();
        for host in ["www.69shuba.com", "101kanshu.com", "101kks.com"] {
            let url = format!("https://{host}/txt/123/9.html");
            let result = read_chapter(&worker, &url, "", Some(&origin)).unwrap();
            let wanted = if host.starts_with("www.") {
                "First part.\nSecond part."
            } else {
                "First part."
            };
            assert_eq!(result.text(), Some(wanted));
        }
        for (host, id, status, reason) in [
            ("101kks.com", 10, 403, "denied"),
            ("101kanshu.com", 11, 200, "verification"),
            ("www.69shuba.com", 12, 403, "denied"),
            ("101kks.com", 13, 200, "wrong_page"),
        ] {
            let url = format!("https://{host}/txt/123/{id}.html");
            let result = read_chapter(&worker, &url, "", Some(&origin)).unwrap();
            assert!(result.text().is_none());
            assert_eq!(
                result.into_value(),
                json!({"status":status,"outcome":reason,"text":null})
            );
        }
        println!("PASS explicit reader pilot: 3 complete chapters, 4 refusals; no real sites");
    }
}
