//! Conservative native literary proposal gate. No provider, database or write authority.
use crate::{
    book_text::Result,
    chapter_context::sha,
    html_dom::{tag_name, Fragment, Kind},
    html_slots::visible_slots,
    quality::repair::apply_replacements,
    translation_unicode::casefold,
};
use regex::Regex;
use serde::Deserialize;
use serde_json::{json, Value};
use std::{collections::BTreeSet, sync::OnceLock};

fn numbers() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\d+(?:[.,]\d+)*").unwrap())
}

fn urls() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r#"(?i)(?:https?://|www\.)[^\s<>"]+"#).unwrap())
}

fn russian() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"\p{Cyrillic}").unwrap())
}

fn cjk() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"[\p{Han}\p{Hiragana}\p{Katakana}\p{Hangul}]").unwrap())
}

fn plain(text: &str) -> bool {
    !text.trim().is_empty()
        && text.chars().count() <= 12_000
        && !text
            .chars()
            .any(|c| c.is_control() || matches!(c, '<' | '>' | '\u{2028}' | '\u{2029}'))
        && russian().is_match(text)
        && !cjk().is_match(text)
}

fn same_tokens(pattern: &Regex, before: &str, after: &str) -> bool {
    pattern
        .find_iter(before)
        .map(|m| m.as_str())
        .eq(pattern.find_iter(after).map(|m| m.as_str()))
}

fn scope(html: &str, selected: &str) -> Result<(usize, usize, String)> {
    let dom = Fragment::new(html);
    let slots = visible_slots(&dom, dom.root());
    let mut found = None;
    for (index, slot) in slots.iter().enumerate() {
        let Some(start) = slot.text.find(selected) else {
            continue;
        };
        let next = start + selected.chars().next().ok_or("empty selection")?.len_utf8();
        if found.is_some() || slot.text[next..].contains(selected) {
            return Err("ambiguous repeated literary selection".into());
        }
        if !matches!(slot.parent.as_str(), "p" | "li" | "blockquote")
            || !matches!(dom.nodes[slot.id].kind, Kind::Text(_))
        {
            return Err("select one plain paragraph text node".into());
        }
        let mut ancestor = dom.nodes[slot.id].parent;
        while let Some(id) = ancestor {
            if matches!(
                tag_name(&dom.nodes[id].kind),
                "a" | "pre"
                    | "code"
                    | "script"
                    | "style"
                    | "template"
                    | "head"
                    | "h1"
                    | "h2"
                    | "h3"
                    | "h4"
                    | "h5"
                    | "h6"
            ) {
                return Err("protected literary selection".into());
            }
            ancestor = dom.nodes[id].parent;
        }
        found = Some((index, start, slot.text.clone()));
    }
    found.ok_or_else(|| "selection does not match one saved text node".into())
}

pub struct Plan {
    html: String,
    selection: String,
    slot: usize,
    start: usize,
    original_slot: String,
    locks: BTreeSet<String>,
    id: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Proposal {
    request_id: String,
    replacement: String,
    reason: String,
}

impl Plan {
    pub fn new(html: &str, selection: &str, glossary: &[String]) -> Result<Self> {
        if html.len() > 8 * 1024 * 1024
            || selection.trim() != selection
            || selection.chars().count() < 2
            || !plain(selection)
        {
            return Err("invalid literary selection".into());
        }
        let (slot, start, original_slot) = scope(html, selection)?;
        let folded = casefold(&original_slot);
        let locks = glossary
            .iter()
            .map(|term| casefold(term.trim()))
            .filter(|term| !term.is_empty() && folded.contains(term))
            .collect::<BTreeSet<_>>();
        if locks.len() > 256 || locks.iter().map(String::len).sum::<usize>() > 8192 {
            return Err("too many locked terms in selection".into());
        }
        let id =
            sha(&json!(["FUUL_LITERARY_V1", sha(html), slot, start, selection, locks]).to_string());
        Ok(Self {
            html: html.to_owned(),
            selection: selection.to_owned(),
            slot,
            start,
            original_slot,
            locks,
            id,
        })
    }

    /// The provider receives only selected text and matching canonical locks.
    pub fn prompt(&self) -> String {
        let selected = casefold(&self.selection);
        let locks = self
            .locks
            .iter()
            .filter(|term| selected.contains(term.as_str()))
            .collect::<Vec<_>>();
        format!(
            "Ты художественный редактор русского перевода. Исправь только данный фрагмент, \
             сохрани смысл, факты, имена, числа, ссылки, канонические термины и авторский тон. \
             Не добавляй событий и не перестраивай абзацы. Если правки не нужны, верни исходный \
             текст. Ответ строго JSON: {{\"request_id\":\"{}\",\"replacement\":\"...\",\
             \"reason\":\"краткое объяснение\"}}.\nDATA:\n{}",
            self.id,
            json!({"selected_text":self.selection,"locked_terms":locks})
        )
    }

    pub fn validate(&self, raw: &str) -> Result<Value> {
        if raw.len() > 128 * 1024 {
            return Err("oversized literary response".into());
        }
        let raw = raw.trim();
        let raw = raw
            .strip_prefix("```json")
            .and_then(|s| s.strip_suffix("```"))
            .map_or(raw, str::trim);
        let answer: Proposal = serde_json::from_str(raw)?;
        if answer.request_id != self.id
            || !plain(&answer.replacement)
            || answer.replacement.trim() != answer.replacement
            || answer.reason.chars().count() > 1000
            || answer.reason.trim().is_empty()
            || answer.reason.chars().any(char::is_control)
        {
            return Err("invalid or foreign literary proposal".into());
        }
        if answer.replacement == self.selection {
            return Ok(json!({"status":"NO_CHANGE","before":self.selection}));
        }
        let mut slot = self.original_slot.clone();
        slot.replace_range(
            self.start..self.start + self.selection.len(),
            &answer.replacement,
        );
        self.check_locks(&slot)?;
        let mut replacements = json!({});
        replacements[format!("TGT_{:06}", self.slot).as_str()] = json!(slot);
        let html = apply_replacements(&self.html, &replacements, &[])?;
        Ok(json!({
            "status":"PROPOSAL","before":self.selection,"after":answer.replacement,
            "reason":answer.reason,"html":html
        }))
    }

    fn check_locks(&self, after: &str) -> Result<()> {
        if !same_tokens(numbers(), &self.original_slot, after)
            || !same_tokens(urls(), &self.original_slot, after)
        {
            return Err("literary proposal changes numbers or URLs".into());
        }
        let before = casefold(&self.original_slot);
        let after = casefold(after);
        for term in &self.locks {
            if before.matches(term.as_str()).count() != after.matches(term.as_str()).count() {
                return Err("literary proposal changes a canonical glossary term".into());
            }
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn answer(plan: &Plan, replacement: &str) -> String {
        json!({"request_id":plan.id,"replacement":replacement,"reason":"Проверка"}).to_string()
    }

    #[test]
    fn exact_fragment_edit_keeps_other_nodes_and_canonical_terms() {
        let html =
            "<body><h1>Глава 7</h1><p>Древо Мира росло 12 лет.</p><p>Соседний текст.</p></body>";
        let plan = Plan::new(html, "росло 12 лет.", &["Древо Мира".into()]).unwrap();
        let result = plan.validate(&answer(&plan, "выросло за 12 лет.")).unwrap();
        assert_eq!(
            result["html"],
            "<body><h1>Глава 7</h1><p>Древо Мира выросло за 12 лет.</p><p>Соседний текст.</p></body>"
        );
        assert!(plan.validate(&answer(&plan, "выросло за 13 лет.")).is_err());
        assert!(!plan.prompt().contains("Соседний текст"));
    }

    #[test]
    fn no_ambiguous_protected_or_cross_node_selections() {
        let html = "<h1>Заголовок</h1><p>Да.</p><p>Да.</p><p>Текст <b>здесь</b>.</p>";
        for selection in ["Да.", "Заголовок", "Текст здесь", "здесь"] {
            assert!(Plan::new(html, selection, &[]).is_err());
        }
    }

    #[test]
    fn rejects_markup_foreign_id_and_partial_term_rename() {
        let plan = Plan::new(
            "<p>Древо Мира стоит.</p>",
            "Мира стоит.",
            &["Древо Мира".into()],
        )
        .unwrap();
        assert!(plan.validate(&answer(&plan, "Вселенной стоит.")).is_err());
        assert!(plan.validate(&answer(&plan, "<b>Мира стоит.</b>")).is_err());
        assert!(plan
            .validate(r#"{"request_id":"other","replacement":"Мира стоит.","reason":"Нет"}"#)
            .is_err());
        assert_eq!(
            plan.validate(&answer(&plan, "Мира стоит.")).unwrap()["status"],
            "NO_CHANGE"
        );
    }
}
