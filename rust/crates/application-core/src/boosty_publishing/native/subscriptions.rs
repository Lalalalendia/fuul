//! Role-scoped subscription discovery and exact level selection.
use super::{poll, BoostyForm};
use crate::boosty_publishing::page::BrowserResult;
use serde_json::{json, Value};
use std::{collections::HashSet, time::Duration};

const LEVEL: &str = r#"[data-test-id="SUBSCRIPTIONLEVELSSELECT:root"]"#;
const OPTIONS: &str = r#"
const visible=e=>{const r=e.getBoundingClientRect();return r.width>0&&r.height>0&&getComputedStyle(e).visibility==='visible';};
const root=arguments[0], box=root.querySelector('[role=listbox],[role=combobox]')||root;
const id=box.getAttribute('aria-controls')||box.getAttribute('aria-owns');
const scope=id ? document.getElementById(id) : root;
if(!scope) return [];
return [...scope.querySelectorAll('[role=option]')].filter(visible).map(e=>({
  element:e,text:e.innerText,key:e.getAttribute('data-value')||e.getAttribute('data-id')||e.id||''
}));
"#;

fn price_line(line: &str) -> bool {
    if line.contains('₽') {
        return true;
    }
    let lower = line.to_lowercase();
    lower
        .strip_prefix("от")
        .is_some_and(|rest| rest.trim_start().starts_with(|c: char| c.is_ascii_digit()))
}

fn parse_level(text: &str) -> Option<(String, String)> {
    let normalized = text.replace('\u{a0}', " ");
    let lines: Vec<&str> = normalized
        .lines()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .collect();
    let index = lines.iter().position(|line| price_line(line))?;
    let name = lines[..index].join(" ");
    if name.is_empty() || name.chars().count() > 120 {
        return None;
    }
    Some((name, lines[index..].join(" ")))
}

fn option_name(row: &Value) -> Option<String> {
    let text = row["text"].as_str()?;
    parse_level(text).map(|(name, _)| name)
}

impl BoostyForm<'_> {
    fn open_levels(&self) -> BrowserResult<()> {
        if !self.options()?.is_empty() {
            return Err("Boosty subscription menu already open".into());
        }
        let root = self.required(LEVEL)?;
        let button = self.script(
            "return arguments[0].querySelector('[role=listbox],[role=combobox]')||arguments[0];",
            vec![root],
        )?;
        self.page.click(&button)?;
        poll(Duration::from_secs(3), || Ok(!self.options()?.is_empty()))
    }

    fn options(&self) -> BrowserResult<Vec<Value>> {
        let root = self.required(LEVEL)?;
        self.script(OPTIONS, vec![root])?
            .as_array()
            .cloned()
            .ok_or("invalid Boosty subscription option receipt".into())
    }

    /// Does not update the SQLite subscription list itself. An empty or
    /// ambiguous observation must never deactivate previously known levels.
    pub fn discover_levels(&self) -> BrowserResult<Vec<Value>> {
        self.open_levels()?;
        let rows = self.options()?;
        let mut seen = HashSet::new();
        let mut output = Vec::new();
        for row in rows {
            let (name, price) = row["text"]
                .as_str()
                .and_then(parse_level)
                .ok_or("unrecognized Boosty subscription option")?;
            if !seen.insert(name.to_lowercase()) {
                return Err("ambiguous Boosty subscription name".into());
            }
            output.push(json!({
                "name":name,"price_text":price,"remote_key":row["key"].as_str().unwrap_or(""),
                "sort_order":output.len()
            }));
        }
        if output.is_empty() {
            return Err("no Boosty subscription levels observed".into());
        }
        // Discovery is a read operation: leave the current value unchanged.
        self.scope()?;
        self.page.press_escape()?;
        poll(Duration::from_secs(3), || Ok(self.options()?.is_empty()))?;
        Ok(output)
    }

    pub fn read_level(&self) -> BrowserResult<String> {
        if !self.options()?.is_empty() {
            return Err("Boosty subscription menu is open".into());
        }
        let root = self.required(LEVEL)?;
        let value = self.script(
            r#"const root=arguments[0],box=root.querySelector('[role=listbox],[role=combobox]')||root;
               if(box.getAttribute('aria-expanded')==='true') return null;
               return box.innerText;"#,
            vec![root],
        )?;
        let text = value
            .as_str()
            .ok_or("missing Boosty level readback")?
            .trim();
        if let Some((name, _)) = parse_level(text) {
            return Ok(name);
        }
        if !text.is_empty() && !text.contains('\n') {
            return Ok(text.to_owned());
        }
        Err("ambiguous Boosty selected level".into())
    }

    pub fn set_level(&self, name: &str) -> BrowserResult<()> {
        if name.trim().is_empty() {
            return Err("empty Boosty subscription name".into());
        }
        if self.read_level().ok().as_deref() == Some(name) {
            return Ok(());
        }
        self.open_levels()?;
        let matches: Vec<Value> = self
            .options()?
            .into_iter()
            .filter(|row| option_name(row).as_deref() == Some(name))
            .collect();
        if matches.len() != 1 {
            return Err("missing or ambiguous Boosty subscription level".into());
        }
        self.scope()?;
        self.page.click(&matches[0]["element"])?;
        poll(Duration::from_secs(3), || {
            Ok(self.read_level().ok().as_deref() == Some(name))
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn levels_need_name_and_price_and_preserve_name() {
        assert_eq!(
            parse_level("Базовый\n100\u{a0}₽"),
            Some(("Базовый".into(), "100 ₽".into()))
        );
        assert_eq!(
            parse_level("Группа\nПремиум\nот 200"),
            Some(("Группа Премиум".into(), "от 200".into()))
        );
        assert!(parse_level("100 ₽").is_none());
        assert!(parse_level("Премиум").is_none());
    }
}
