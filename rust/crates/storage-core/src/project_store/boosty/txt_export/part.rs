//! Validate all selected rows before creating an output directory.
use super::super::txt_model::TxtExportOptions;
use crate::Result;
use serde_json::Value;

pub(super) struct Part<'a> {
    pub number: i64,
    pub first: i64,
    pub last: i64,
    pub title: &'a str,
    pub body: &'a str,
    pub status: &'a str,
    pub date: String,
    pub access: &'a str,
    pub level: String,
}

fn text<'a>(row: &'a Value, key: &str) -> &'a str {
    row[key].as_str().unwrap_or("")
}

fn positive(row: &Value, key: &str) -> Result<i64> {
    row[key]
        .as_i64()
        .filter(|n| *n > 0)
        .ok_or_else(|| format!("invalid Boosty TXT {key}").into())
}

impl<'a> Part<'a> {
    pub(super) fn from_row(row: &'a Value, options: &TxtExportOptions<'_>) -> Result<Self> {
        let number = positive(row, "part_number")?;
        let first = positive(row, "first_chapter_index")?;
        let last = positive(row, "last_chapter_index")?;
        if last < first
            || row["project_id"] != options.project_id
            || row["account_id"] != options.account_id
        {
            return Err("invalid Boosty TXT range or scope".into());
        }
        let title = text(row, "title").trim();
        let body = text(row, "body_text");
        if title.is_empty() || body.trim().is_empty() {
            return Err("missing Boosty TXT title or body".into());
        }
        let status = text(row, "status");
        let mut level = text(row, "subscription_level_name").to_owned();
        if level.is_empty() {
            if let Some(value) = row["subscription_level_id"]
                .as_i64()
                .and_then(|id| options.level_names.get(&id))
            {
                level.clone_from(value);
            }
        }
        Ok(Self {
            number,
            first,
            last,
            title,
            body,
            status: if status.is_empty() { "preview" } else { status },
            date: text(row, "scheduled_at")
                .replace('T', " ")
                .chars()
                .take(19)
                .collect(),
            access: text(row, "access_mode"),
            level,
        })
    }

    pub(super) fn filename(&self) -> String {
        format!(
            "Часть_{:04}_Главы_{:05}-{:05}.txt",
            self.number, self.first, self.last
        )
    }

    pub(super) fn range(&self) -> String {
        format!("{}–{}", self.first, self.last)
    }
}

pub(super) fn safe_filename(raw: &str, limit: usize) -> String {
    let replaced: String = raw
        .chars()
        .map(|c| {
            if c <= '\u{001f}' || "\\/:*?\"<>|".contains(c) {
                '_'
            } else {
                c
            }
        })
        .collect();
    let joined = replaced.split_whitespace().collect::<Vec<_>>().join(" ");
    let truncated: String = joined
        .trim_matches([' ', '.'])
        .chars()
        .take(limit)
        .collect();
    let value = truncated.trim_matches([' ', '.']);
    if value.is_empty() {
        return "Книга".into();
    }
    let first = value.split('.').next().unwrap_or("").to_ascii_uppercase();
    let reserved = matches!(first.as_str(), "CON" | "PRN" | "AUX" | "NUL")
        || ["COM", "LPT"].iter().any(|prefix| {
            first.strip_prefix(prefix).is_some_and(|tail| {
                matches!(tail, "1" | "2" | "3" | "4" | "5" | "6" | "7" | "8" | "9")
            })
        });
    if reserved {
        format!("_{value}")
    } else {
        value.to_owned()
    }
}
