//! Typed source read contract for controlled local source-layout fixtures.
use fuul_source_core::reader_page::{self, ReaderPage};
use serde_json::{json, Value};

type Result<T> = std::result::Result<T, String>;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SourceLayout {
    Shuba,
    Kanshu101,
    Kks101,
}

impl SourceLayout {
    pub fn from_name(name: &str) -> Option<Self> {
        match name {
            "69shuba" => Some(Self::Shuba),
            "101kanshu" => Some(Self::Kanshu101),
            "101kks" => Some(Self::Kks101),
            _ => None,
        }
    }

    pub(super) fn name(self) -> &'static str {
        match self {
            Self::Shuba => "69shuba",
            Self::Kanshu101 => "101kanshu",
            Self::Kks101 => "101kks",
        }
    }
}

#[derive(Debug, PartialEq, Eq)]
pub enum ChapterRead {
    Ready(ReaderPage),
    Unavailable { status: u64, reason: String },
}

impl ChapterRead {
    /// Only confirmed content is eligible for a later explicit import.
    pub fn text(&self) -> Option<&str> {
        match self {
            Self::Ready(page) => Some(&page.text),
            Self::Unavailable { .. } => None,
        }
    }

    pub fn into_value(self) -> Value {
        match self {
            Self::Ready(page) => json!({"status":200,"outcome":"ready","text":page.text}),
            Self::Unavailable { status, reason } => {
                json!({"status":status,"outcome":reason,"text":null})
            }
        }
    }

    pub fn into_parser_value(self) -> Value {
        match self {
            Self::Ready(page) => json!({
                "status":200,"outcome":"ready","text":page.text,
                "title":page.title,"warning":page.warning
            }),
            Self::Unavailable { status, reason } => {
                json!({"status":status,"outcome":reason,"text":null,"title":null,"warning":null})
            }
        }
    }

    pub(super) fn decode(value: Value, layout: SourceLayout) -> Result<Self> {
        let status = value["status"].as_u64().ok_or("missing source status")?;
        let reason = value["outcome"].as_str().ok_or("missing source outcome")?;
        if value
            .as_object()
            .is_none_or(|object| object.len() != 3 || !object.contains_key("html"))
        {
            return Err("invalid source receipt fields".into());
        }
        match (status, reason, value["html"].as_str()) {
            (200, "ready", Some(html)) if !html.trim().is_empty() => {
                match reader_page::parse(layout.name(), html, "") {
                    Ok(page) => Ok(Self::Ready(page)),
                    Err(error) => Ok(Self::Unavailable {
                        status,
                        reason: error.reason().into(),
                    }),
                }
            }
            (200, "empty" | "ambiguous" | "verification" | "wrong_page", None)
                if value["html"].is_null() =>
            {
                Ok(Self::Unavailable {
                    status,
                    reason: reason.into(),
                })
            }
            (400..=599, "denied", None) if value["html"].is_null() => Ok(Self::Unavailable {
                status,
                reason: reason.into(),
            }),
            _ => Err("unconfirmed source content".into()),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::{ChapterRead, SourceLayout};
    use serde_json::json;

    #[test]
    fn only_confirmed_nonempty_content_can_be_imported() {
        let layout = SourceLayout::Kks101;
        let ready = ChapterRead::decode(
            json!({"status":200,"outcome":"ready","html":"<div id='txtcontent'>Local chapter</div>"}),
            layout,
        )
        .unwrap();
        assert_eq!(ready.text(), Some("Local chapter"));
        let denied = ChapterRead::decode(
            json!({"status":403,"outcome":"denied","html":null}),
            layout,
        )
        .unwrap();
        assert_eq!(denied.text(), None);
        let empty = ChapterRead::decode(
            json!({"status":200,"outcome":"ready","html":"<p>Wrong container</p>"}),
            layout,
        )
        .unwrap();
        assert_eq!(empty.text(), None);
        for value in [
            json!({"status":200,"outcome":"ready","html":" "}),
            json!({"status":403,"outcome":"ready","html":"Not a chapter"}),
            json!({"status":200,"outcome":"verification","html":"Not a chapter"}),
            json!({"status":200,"outcome":"empty"}),
            json!({"status":200,"outcome":"empty","other":null}),
            json!({"status":200,"outcome":"ready","html":"x","extra":true}),
        ] {
            assert!(ChapterRead::decode(value, layout).is_err());
        }
        assert!(SourceLayout::from_name("other").is_none());
    }
}
