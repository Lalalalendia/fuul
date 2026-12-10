//! Preserve paragraph boundaries and prefer the current plain-text mirror.
use crate::{
    book_text::{lf, trim, Result},
    chapter_numbers::extract_chapter_number_smart,
    html_dom::{name, Fragment, Kind},
    publish_text::extract_title_body,
};
use serde::Serialize;
use serde_json::Value;

#[derive(Clone, Debug, Serialize)]
pub struct ChapterBlock {
    pub project_source_id: i64,
    pub chapter_index: i64,
    pub title: String,
    pub body: String,
    pub text: String,
}

impl ChapterBlock {
    pub fn char_count(&self) -> usize {
        self.text.chars().count()
    }
}

const BLOCKS: &[&str] = &[
    "p",
    "div",
    "section",
    "article",
    "blockquote",
    "ul",
    "ol",
    "li",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "pre",
    "tr",
];

fn visible(tree: &Fragment, id: usize, out: &mut String) {
    let node = &tree.nodes[id];
    match &node.kind {
        Kind::Text(s) => out.push_str(s),
        Kind::Root | Kind::Tag(..) => {
            let tag = name(&node.kind);
            if matches!(tag, "script" | "style" | "noscript") {
                return;
            }
            if tag == "br" {
                out.push('\n');
                return;
            }
            let boundary = BLOCKS.contains(&tag);
            if boundary {
                out.push_str("\n\n");
            }
            for &child in &node.children {
                visible(tree, child, out);
            }
            if boundary {
                out.push_str("\n\n");
            }
        }
        _ => {}
    }
}

pub(super) fn plain_html(html: &str) -> String {
    let tree = Fragment::new(trim(html));
    let mut raw = String::new();
    visible(&tree, tree.root(), &mut raw);
    let joined = lf(&raw)
        .split('\n')
        .map(trim)
        .collect::<Vec<_>>()
        .join("\n");
    let mut result = String::new();
    let mut newlines = 0;
    for ch in joined.chars() {
        if ch == '\n' {
            newlines += 1;
            if newlines <= 2 {
                result.push(ch);
            }
        } else {
            newlines = 0;
            result.push(ch);
        }
    }
    trim(&result).to_owned()
}

fn plain_title(text: &str) -> Result<Option<(String, String)>> {
    let normalized = lf(text);
    let Some((i, title)) = normalized
        .split('\n')
        .enumerate()
        .find(|(_, s)| !trim(s).is_empty())
    else {
        return Ok(None);
    };
    if extract_chapter_number_smart(trim(title))?.is_none() {
        return Ok(None);
    }
    let body = normalized
        .split('\n')
        .skip(i + 1)
        .collect::<Vec<_>>()
        .join("\n");
    Ok((!trim(&body).is_empty()).then(|| (trim(title).to_owned(), trim(&body).to_owned())))
}

fn compact(s: &str) -> String {
    s.chars().filter(|c| !c.is_whitespace()).collect()
}
fn structure(index: i64, html: &str, plain: &str, body: String) -> Result<String> {
    let markup = html.to_lowercase();
    if !trim(html).is_empty()
        && markup.matches("<p").count() + markup.matches("<br").count()
            > body.matches('\n').count() + 1
    {
        let (_, candidate) = extract_title_body(index, html, plain)?;
        let candidate = plain_html(&candidate);
        if candidate.matches('\n').count() > body.matches('\n').count()
            && compact(&candidate) == compact(&body)
        {
            return Ok(candidate);
        }
    }
    Ok(body)
}

pub fn build_block(row: &Value, source: i64) -> Result<ChapterBlock> {
    let index = row["chapter_index"]
        .as_i64()
        .filter(|i| *i > 0)
        .ok_or("invalid chapter index")?;
    let plain = row["translated_text"].as_str().unwrap_or("");
    let html = row["translated_html"].as_str().unwrap_or("");
    if trim(plain).is_empty() && trim(html).is_empty() {
        return Err("chapter has no translation".into());
    }
    let (title, mut body) = match plain_title(plain)? {
        Some((title, body)) => (title, structure(index, html, plain, body)?),
        None => {
            let (title, body) = extract_title_body(index, html, plain)?;
            (
                if trim(&title).is_empty() {
                    format!("Глава {index}")
                } else {
                    trim(&title).to_owned()
                },
                plain_html(&body),
            )
        }
    };
    if body.is_empty() {
        let normalized = lf(plain);
        let mut lines = normalized
            .split('\n')
            .map(str::trim_end)
            .skip_while(|s| trim(s).is_empty())
            .peekable();
        if lines.peek().is_some_and(|s| trim(s) == title) {
            lines.next();
        }
        body = trim(&lines.collect::<Vec<_>>().join("\n")).to_owned();
    }
    if body.is_empty() {
        return Err("empty body after chapter title".into());
    }
    let text = format!("{title}\n\n{body}");
    Ok(ChapterBlock {
        project_source_id: source,
        chapter_index: index,
        title,
        body,
        text,
    })
}
