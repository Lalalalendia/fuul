//! TXT analyzer and non-destructive TOC editing; marker selection remains a caller concern.
use crate::book_text::{py_space, trim, Result};
use regex::{Regex, RegexBuilder};
use serde_json::{json, Value};
use std::sync::OnceLock;
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Boundary {
    pub line_idx: usize,
    pub title: String,
    pub char_idx: usize,
}
pub fn lines(text: &str) -> Vec<&str> {
    if text.is_empty() {
        return Vec::new();
    }
    static RE: OnceLock<Regex> = OnceLock::new();
    let re = RE
        .get_or_init(|| Regex::new(r"\r\n|[\n\r\x0b\x0c\x1c-\x1e\u{85}\u{2028}\u{2029}]").unwrap());
    let mut out = Vec::new();
    let mut start = 0;
    for m in re.find_iter(text) {
        out.push(&text[start..m.start()]);
        start = m.end();
    }
    if start < text.len() {
        out.push(&text[start..]);
    }
    out
}
fn offsets(ls: &[&str]) -> Vec<usize> {
    let mut total = 0;
    ls.iter()
        .map(|s| {
            let v = total;
            total += s.chars().count() + 1;
            v
        })
        .collect()
}
fn indent(s: &str) -> bool {
    s.chars().next().is_some_and(py_space)
}
pub fn scan(text: &str, pattern: Option<&str>) -> Result<Vec<Boundary>> {
    let ls = lines(text);
    let offset = offsets(&ls);
    let context = pattern == Some("__CONTEXT_INDENT_ANALYSIS__");
    let marker = match pattern {
        Some(p) if !p.is_empty() && !context => {
            Some(RegexBuilder::new(p).case_insensitive(true).build()?)
        }
        _ => None,
    };
    let mut out = Vec::new();
    for (i, s) in ls.iter().enumerate() {
        let t = trim(s);
        if t.is_empty() {
            continue;
        }
        let hit = if let Some(re) = &marker {
            re.find(t).is_some_and(|m| m.start() == 0)
        } else {
            context
                && t.chars().count() < 300
                && !indent(s)
                && ls
                    .get(i + 1)
                    .is_some_and(|x| !trim(x).is_empty() && indent(x))
        };
        if hit {
            out.push(Boundary {
                line_idx: i,
                title: t.to_owned(),
                char_idx: offset[i],
            });
        }
    }
    Ok(out)
}
pub fn as_json(b: &Boundary) -> Value {
    json!({"line_idx":b.line_idx,"title":b.title,"char_idx":b.char_idx})
}
fn with_newline(ls: &[&str]) -> String {
    ls.iter().map(|l| format!("{l}\n")).collect()
}
fn chunks(text: &str, b: &[Boundary]) -> Vec<(String, String)> {
    let ls = lines(text);
    let mut out = Vec::new();
    if b.is_empty() {
        let raw = ls.concat();
        if !trim(&raw).is_empty() {
            out.push(("Весь текст".into(), raw));
        }
        return out;
    }
    if b[0].line_idx > 0 {
        let pre = &ls[..b[0].line_idx];
        let raw = pre.concat();
        if !trim(&raw).is_empty() {
            let title = if trim(&raw).chars().count() < 500 {
                "Начало / Метаданные"
            } else {
                "Предисловие"
            };
            out.push((title.to_owned(), with_newline(pre)));
        }
    }
    for (i, m) in b.iter().enumerate() {
        let end = b.get(i + 1).map(|x| x.line_idx).unwrap_or(ls.len());
        out.push((m.title.clone(), with_newline(&ls[m.line_idx + 1..end])));
    }
    out
}
pub fn split(text: &str, pattern: Option<&str>) -> Result<Vec<(String, String)>> {
    Ok(chunks(text, &scan(text, pattern)?)
        .into_iter()
        .filter(|(_, body)| !trim(body).is_empty())
        .collect())
}
pub fn stats(text: &str, pattern: Option<&str>) -> Result<Value> {
    let chunks = chunks(text, &scan(text, pattern)?);
    if chunks.is_empty() {
        return Ok(json!({"count":0,"min_val":0,"max_val":0,"avg":0}));
    }
    let lengths: Vec<usize> = chunks
        .iter()
        .map(|(_, s)| trim(s).chars().count())
        .collect();
    let mut min = 0;
    let mut max = 0;
    for i in 1..lengths.len() {
        if lengths[i] < lengths[min] {
            min = i;
        }
        if lengths[i] > lengths[max] {
            max = i;
        }
    }
    let snippet = |i: usize| trim(&chunks[i].1).chars().take(150).collect::<String>();
    Ok(
        json!({"count":chunks.len(),"has_preamble":matches!(chunks[0].0.as_str(),"Начало / Метаданные"|"Предисловие"),"min_val":lengths[min],"min_title":chunks[min].0,"min_snippet":snippet(min),"max_val":lengths[max],"max_title":chunks[max].0,"max_snippet":snippet(max),"avg":lengths.iter().sum::<usize>() as f64/lengths.len() as f64}),
    )
}
pub struct Editor<'a> {
    ls: Vec<&'a str>,
    boundaries: Vec<Boundary>,
    undo: Vec<Boundary>,
}
impl<'a> Editor<'a> {
    pub fn new(text: &'a str, mut boundaries: Vec<Boundary>) -> Result<Self> {
        let ls = lines(text);
        let off = offsets(&ls);
        boundaries.sort_by_key(|x| x.line_idx);
        if boundaries.iter().any(|b| b.line_idx >= ls.len())
            || boundaries
                .windows(2)
                .any(|p| p[0].line_idx == p[1].line_idx)
        {
            return Err("invalid or duplicate TXT boundary".into());
        }
        for b in &mut boundaries {
            b.char_idx = off[b.line_idx];
        }
        Ok(Self {
            ls,
            boundaries,
            undo: Vec::new(),
        })
    }
    pub fn boundaries(&self) -> &[Boundary] {
        &self.boundaries
    }
    pub fn rename(&mut self, line: usize, title: &str) -> Result<()> {
        let b = self
            .boundaries
            .iter_mut()
            .find(|b| b.line_idx == line)
            .ok_or("unknown boundary")?;
        b.title = title.to_owned();
        Ok(())
    }
    pub fn add(&mut self, line: usize, title: &str) -> Result<()> {
        if line >= self.ls.len() || self.boundaries.iter().any(|b| b.line_idx == line) {
            return Err("invalid or duplicate TXT boundary".into());
        }
        self.boundaries.push(Boundary {
            line_idx: line,
            title: title.to_owned(),
            char_idx: self.ls[..line].iter().map(|s| s.chars().count() + 1).sum(),
        });
        self.boundaries.sort_by_key(|x| x.line_idx);
        Ok(())
    }
    pub fn merge_false_boundary(&mut self, line: usize) -> Result<()> {
        let pos = self
            .boundaries
            .iter()
            .position(|b| b.line_idx == line)
            .ok_or("unknown boundary")?;
        if pos == 0 {
            return Err("first chapter boundary cannot be removed".into());
        }
        self.undo.push(self.boundaries.remove(pos));
        Ok(())
    }
    pub fn undo_merge(&mut self) -> Result<bool> {
        if let Some(b) = self.undo.last() {
            if self.boundaries.iter().any(|x| x.line_idx == b.line_idx) {
                return Err("boundary already exists".into());
            }
            self.boundaries.push(self.undo.pop().unwrap());
            self.boundaries.sort_by_key(|x| x.line_idx);
            Ok(true)
        } else {
            Ok(false)
        }
    }
    pub fn assemble(&self) -> Vec<(String, String)> {
        self.boundaries
            .iter()
            .enumerate()
            .map(|(i, b)| {
                let end = self
                    .boundaries
                    .get(i + 1)
                    .map(|m| m.line_idx)
                    .unwrap_or(self.ls.len());
                let start = if b.line_idx == 0
                    && matches!(
                        b.title.as_str(),
                        "Начало / Предисловие" | "Начало / Метаданные"
                    ) {
                    0
                } else {
                    b.line_idx + 1
                };
                (b.title.clone(), with_newline(&self.ls[start.min(end)..end]))
            })
            .collect()
    }
}
