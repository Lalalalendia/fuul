//! Typed source read contract for controlled local source-layout fixtures.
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
    Ready(String),
    Unavailable { status: u64, reason: String },
}

impl ChapterRead {
    /// Only confirmed content is eligible for a later explicit import.
    pub fn text(&self) -> Option<&str> {
        match self {
            Self::Ready(text) => Some(text),
            Self::Unavailable { .. } => None,
        }
    }

    pub fn into_value(self) -> Value {
        match self {
            Self::Ready(text) => json!({"status":200,"outcome":"ready","text":text}),
            Self::Unavailable { status, reason } => {
                json!({"status":status,"outcome":reason,"text":null})
            }
        }
    }

    pub(super) fn decode(value: Value) -> Result<Self> {
        let status = value["status"].as_u64().ok_or("missing source status")?;
        let reason = value["outcome"].as_str().ok_or("missing source outcome")?;
        if value
            .as_object()
            .is_none_or(|object| object.len() != 3 || !object.contains_key("text"))
        {
            return Err("invalid source receipt fields".into());
        }
        match (status, reason, value["text"].as_str()) {
            (200, "ready", Some(text)) if !text.trim().is_empty() => {
                Ok(Self::Ready(text.to_owned()))
            }
            (200, "empty" | "ambiguous" | "verification" | "wrong_page", None)
                if value["text"].is_null() =>
            {
                Ok(Self::Unavailable {
                    status,
                    reason: reason.into(),
                })
            }
            (400..=599, "denied", None) if value["text"].is_null() => Ok(Self::Unavailable {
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
        let ready = ChapterRead::decode(json!({
            "status":200,"outcome":"ready","text":"Local chapter"
        }))
        .unwrap();
        assert_eq!(ready.text(), Some("Local chapter"));
        let denied = ChapterRead::decode(json!({
            "status":403,"outcome":"denied","text":null
        }))
        .unwrap();
        assert_eq!(denied.text(), None);
        for value in [
            json!({"status":200,"outcome":"ready","text":" "}),
            json!({"status":403,"outcome":"ready","text":"Not a chapter"}),
            json!({"status":200,"outcome":"verification","text":"Not a chapter"}),
            json!({"status":200,"outcome":"empty"}),
            json!({"status":200,"outcome":"empty","other":null}),
            json!({"status":200,"outcome":"ready","text":"x","extra":true}),
        ] {
            assert!(ChapterRead::decode(value).is_err());
        }
        assert!(SourceLayout::from_name("other").is_none());
    }
}
