//! One bounded optional tag attempt. Never search arbitrary inputs or scroll.
use super::{poll, BoostyForm, TagResult};
use crate::boosty_publishing::page::BrowserResult;
use serde_json::Value;
use std::time::Duration;

const INPUT: &str = r#"input[placeholder*="Введите теги"],input[placeholder*="тег" i],input[name*="tag" i],[data-test-id*="tag" i] input"#;

fn fit_tag(raw: &str, max_units: usize) -> String {
    let mut remaining = max_units.min(40);
    raw.trim()
        .chars()
        .take_while(|c| {
            if let Some(next) = remaining.checked_sub(c.len_utf16()) {
                remaining = next;
                true
            } else {
                false
            }
        })
        .collect::<String>()
        .trim_end()
        .to_owned()
}

impl BoostyForm<'_> {
    fn tag_value(&self, field: &Value) -> BrowserResult<String> {
        self.script("return arguments[0].value;", vec![field.clone()])?
            .as_str()
            .map(str::to_owned)
            .ok_or("Boosty tag input readback unavailable".into())
    }

    fn enter_tag(&self, field: &Value, raw: &str) -> BrowserResult<String> {
        let value = self.script("return arguments[0].maxLength;", vec![field.clone()])?;
        let limit = value.as_i64().ok_or("invalid Boosty tag limit")?;
        let limit = usize::try_from(limit).unwrap_or(40);
        let tag = fit_tag(raw, limit);
        if tag.is_empty() {
            return Err("empty Boosty tag".into());
        }
        self.replace(field, &tag)?;
        if self.tag_value(field)? != tag {
            return Err("Boosty tag input mismatch".into());
        }
        if self.script(
            "return document.activeElement===arguments[0]&&arguments[0].form===null;",
            vec![field.clone()],
        )? != true
        {
            return Err("Boosty tag focus or form association changed".into());
        }
        self.page.press_enter()?;
        poll(Duration::from_secs(2), || {
            Ok(self.tag_value(field)?.is_empty())
        })?;
        Ok(tag)
    }

    /// A failed optional tag is skipped only after its pending input is
    /// confirmed empty; a changed page or unverified cleanup is a hard error.
    pub fn set_optional_tag(&self, raw: &str) -> BrowserResult<TagResult> {
        if raw.trim().is_empty() {
            return Ok(TagResult::Skipped);
        }
        let Some(field) = self.unique(INPUT)? else {
            return Ok(TagResult::Skipped);
        };
        // Enter on a form-associated input can submit the entire form.
        // Without positive knowledge of the handler, skip that optional tag.
        if self.script("return arguments[0].form!==null;", vec![field.clone()])? == true {
            return Ok(TagResult::Skipped);
        }
        if !self.tag_value(&field)?.trim().is_empty() {
            return Err("existing uncommitted Boosty tag refused".into());
        }
        match self.enter_tag(&field, raw) {
            Ok(tag) => Ok(TagResult::Applied(tag)),
            Err(_) => {
                self.scope()?;
                if !self.tag_value(&field)?.is_empty() {
                    self.page.clear(&field)?;
                }
                if !self.tag_value(&field)?.is_empty() {
                    return Err("Boosty optional tag cleanup not confirmed".into());
                }
                Ok(TagResult::Skipped)
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn tag_limit_respects_unicode_and_keeps_title_unchanged() {
        assert_eq!(fit_tag("  Книга  ", 40), "Книга");
        assert_eq!(fit_tag("🐼🐼", 3), "🐼");
        assert_eq!(fit_tag("🐼", 1), "");
        assert_eq!(fit_tag(&"a".repeat(80), 90).len(), 40);
    }
}
