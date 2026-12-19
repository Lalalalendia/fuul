//! Only exact, legacy-defined book bindings. Unknown routes stay offline.
use super::registry::{profile, Profile};

type Result<T> = std::result::Result<T, &'static str>;

#[derive(Clone, Debug)]
pub struct ProfileBook {
    spec: &'static Profile,
    id: String,
}

fn slug(value: &str) -> bool {
    !value.is_empty()
        && value.len() <= 128
        && value
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_'))
}

fn chapter_stem(value: &str) -> bool {
    slug(value)
        && ![
            "index",
            "catalog",
            "catalogue",
            "list",
            "dir",
            "login",
            "search",
            "xiaoshuo",
        ]
        .iter()
        .any(|reserved| value.eq_ignore_ascii_case(reserved))
}

fn strip_host<'a>(spec: &Profile, url: &'a str) -> Option<&'a str> {
    let rest = url.strip_prefix("https://")?;
    let (host, _) = rest.split_once('/')?;
    if host.strip_prefix("www.").unwrap_or(host) != spec.domain {
        return None;
    }
    Some(&rest[host.len()..])
}

fn numeric_book(domain: &str) -> bool {
    matches!(
        domain,
        "wtr-lab.com" | "shubaowb.com" | "sudugu.org" | "banxianovel.com" | "banxiatw.com"
    )
}

fn id_for<'a>(spec: &Profile, path: &'a str) -> Option<&'a str> {
    if spec.prefix.is_empty() {
        return None;
    }
    let path = path.strip_suffix('/').unwrap_or(path);
    let id = if spec.domain == "wtr-lab.com" {
        path.strip_prefix(spec.prefix)
            .or_else(|| path.strip_prefix("/novel/"))?
    } else {
        path.strip_prefix(spec.prefix)?
    };
    let id = if spec.suffix == ".html" {
        id.strip_suffix(".html")?
    } else if spec.domain == "shubaowb.com" {
        id.strip_suffix("/dir/1.html")?
    } else {
        id
    };
    if !slug(id)
        || numeric_book(spec.domain)
            && (id.len() > 20 || !id.bytes().all(|b| b.is_ascii_digit()))
    {
        return None;
    }
    Some(id)
}

impl ProfileBook {
    pub fn parse(url: &str) -> Result<Self> {
        let host = url
            .strip_prefix("https://")
            .and_then(|s| s.split_once('/'))
            .map(|pair| pair.0)
            .ok_or("profile_https_book_required")?;
        let spec = profile(host).ok_or("profile_unknown_domain")?;
        let id = strip_host(spec, url)
            .and_then(|path| id_for(spec, path))
            .ok_or("profile_book_route_not_confirmed")?;
        Ok(Self {
            spec,
            id: id.into(),
        })
    }

    pub fn spec(&self) -> &'static Profile {
        self.spec
    }
    pub fn id(&self) -> &str {
        &self.id
    }
    pub fn domain(&self) -> &'static str {
        self.spec.domain
    }
    pub fn origin(&self) -> &'static str {
        self.spec.origin
    }

    pub fn url(&self) -> String {
        format!(
            "{}{}{}{}",
            self.spec.origin, self.spec.prefix, self.id, self.spec.suffix
        )
    }

    pub fn browser_only(&self) -> bool {
        matches!(self.domain(), "banxianovel.com" | "banxiatw.com")
    }

    pub(super) fn directory(&self) -> String {
        let prefix = match self.domain() {
            "banxianovel.com" => "/read/",
            "banxiatw.com" => "/banxiachapter/",
            _ => self.spec.prefix,
        };
        format!("{prefix}{}/", self.id)
    }

    fn relative<'a>(&self, path: &'a str) -> Option<&'a str> {
        let directory = self.directory();
        path.strip_prefix(directory.as_str())
    }

    /// Chapter links must be positively observed beneath the exact selected
    /// book directory. No guessed sibling routes, tokens, redirects or queries.
    pub fn logical(&self, url: &str) -> bool {
        self.parts(url).is_some_and(|(_, _, n)| n == 1)
    }

    pub(super) fn parts<'a>(&self, url: &'a str) -> Option<(&'a str, &'a str, usize)> {
        let path = url.strip_prefix(self.spec.origin)?;
        let file = self.relative(path)?;
        if self.browser_only() {
            let id = file.strip_suffix(".html")?;
            return (!id.is_empty() && id.len() <= 20 && id.bytes().all(|b| b.is_ascii_digit()))
                .then_some((id, "html", 1));
        }
        let (stem, extension) = file.rsplit_once('.').map_or((file, ""), |(a, b)| (a, b));
        if !matches!(extension, "" | "html" | "htm") {
            return None;
        }
        let separator = if self.domain() == "sudugu.org" {
            '-'
        } else {
            '_'
        };
        let (chapter, page) = if let Some((id, number)) = stem.rsplit_once(separator) {
            if number.bytes().all(|b| b.is_ascii_digit()) && !number.is_empty() {
                let n = number.parse::<usize>().ok()?;
                if n < 2 || n.to_string() != number {
                    return None;
                }
                (id, n)
            } else {
                (stem, 1)
            }
        } else {
            (stem, 1)
        };
        let numeric = self.domain() != "sudugu.org"
            || (chapter.bytes().all(|b| b.is_ascii_digit()) && extension == "html");
        (chapter_stem(chapter) && numeric && page <= self.spec.pages)
            .then_some((chapter, extension, page))
    }

    pub(super) fn resolve(&self, base: &str, href: &str) -> Option<String> {
        let href = href.trim().split('#').next()?;
        if href.is_empty() || href.contains('?') || href.contains('%') || href.contains('\\') {
            return None;
        }
        let target = if href.starts_with("https://") {
            format!("{}{}", self.spec.origin, strip_host(self.spec, href)?)
        } else if href.starts_with('/') && !href.starts_with("//") {
            format!("{}{href}", self.spec.origin)
        } else if self.domain() == "shubaowb.com"
            && base.starts_with(&format!("{}{}dir/", self.origin(), self.directory()))
            && href.starts_with("../")
        {
            format!("{}{}{}", self.origin(), self.directory(), &href[3..])
        } else {
            if href.starts_with('/')
                || href.contains(':')
                || href.split('/').any(|p| p == "." || p == "..")
            {
                return None;
            }
            format!("{}/{href}", base.rsplit_once('/')?.0)
        };
        self.parts(&target)?;
        Some(target)
    }
}
