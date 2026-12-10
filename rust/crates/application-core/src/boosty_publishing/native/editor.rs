//! Preserve actual Editor.js paragraphs through native keyboard operations.
use super::{poll, BoostyForm, EDITOR};
use crate::boosty_publishing::page::{BrowserResult, Control};
use fuul_source_core::boosty::editor_lines_match;
use serde_json::{json, Value};
use std::time::Duration;

const EDITABLE: &str =
    r#"[data-test-id="RICHEDITOR:EDITOR_JS"] .ce-paragraph[contenteditable="true"]"#;
const REDACTOR: &str = r#"[data-test-id="RICHEDITOR:EDITOR_JS"] .codex-editor__redactor"#;

fn decoded_lines(value: Value) -> BrowserResult<Vec<String>> {
    value
        .as_array()
        .ok_or("invalid Boosty editor readback")?
        .iter()
        .map(|v| {
            v.as_str()
                .map(str::to_owned)
                .ok_or_else(|| "invalid Boosty paragraph".into())
        })
        .collect()
}

impl BoostyForm<'_> {
    pub fn read_body(&self) -> BrowserResult<Vec<String>> {
        let root = self.required(EDITOR)?;
        decoded_lines(self.script(
            "return [...arguments[0].querySelectorAll('.ce-block .ce-paragraph')].map(e=>e.innerText??e.textContent??'');",
            vec![root],
        )?)
    }

    fn focus_editor(&self) -> BrowserResult<()> {
        if self.unique(EDITABLE)?.is_none() {
            self.page.click(&self.required(REDACTOR)?)?;
        }
        let blocks = self.read_body()?;
        if blocks.len() != 1 || !blocks[0].trim().is_empty() {
            return Err("Boosty editor is not a fresh empty paragraph".into());
        }
        self.page.click(&self.required(EDITABLE)?)?;
        self.check_editor_focus()
    }

    fn check_editor_focus(&self) -> BrowserResult<()> {
        let root = self.required(EDITOR)?;
        let focused = self.script(
            "const e=document.activeElement;return !!e&&e.isContentEditable&&arguments[0].contains(e);",
            vec![root],
        )?;
        if focused != true {
            return Err("Boosty editor lost keyboard focus".into());
        }
        Ok(())
    }

    /// Refuse nonempty drafts rather than clearing an unknown remote document.
    pub fn set_body(&self, lines: &[String], control: &dyn Control) -> BrowserResult<()> {
        if lines.is_empty() || lines.iter().all(|line| line.trim().is_empty()) {
            return Err("empty Boosty body".into());
        }
        self.focus_editor()?;
        for (index, line) in lines.iter().enumerate() {
            if control.stopped() {
                return Err("Boosty editor insertion stopped".into());
            }
            self.check_editor_focus()?;
            if index != 0 {
                self.page.press_enter()?;
                self.check_editor_focus()?;
            }
            if !line.is_empty() {
                self.page.insert_text(line)?;
            }
        }
        poll(Duration::from_secs(3), || {
            Ok(editor_lines_match(lines, &self.read_body()?))
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn readback_requires_strings_and_preserves_blank_blocks() {
        assert_eq!(
            decoded_lines(json!(["林月", "", "🐼"])).unwrap(),
            ["林月", "", "🐼"]
        );
        assert!(decoded_lines(json!(["chapter", null])).is_err());
        assert!(decoded_lines(Value::Null).is_err());
    }
}
