//! Legacy validate_html_structure, before terminology and media restoration.
use super::{normalization, paragraphs};
use crate::{
    book_text::trim,
    html_dom::{name, Fragment},
};
use flate2::{write::ZlibEncoder, Compression};
use regex::Regex;
use std::{io::Write, sync::OnceLock};

fn p_balance(html: &str) -> (usize, i64) {
    static P: OnceLock<(Regex, Regex)> = OnceLock::new();
    let (open, close) = P.get_or_init(|| {
        (
            Regex::new(r"(?i)<p(?:\s|>)").unwrap(),
            Regex::new(r"(?i)</p>").unwrap(),
        )
    });
    let openings = open.find_iter(html).count();
    let closings = close.find_iter(html).count();
    (openings, openings as i64 - closings as i64)
}

fn body_start(html: &str) -> bool {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"(?i)<body\b").unwrap())
        .is_match(html)
}

fn fundamental(source: &str, target: &str) -> Option<String> {
    let s = source.to_ascii_lowercase();
    let t = target.to_ascii_lowercase();
    if body_start(&s) && s.contains("</body>") && !(body_start(&t) && t.contains("</body>")) {
        return Some("API не вернуло ожидаемую обертку <body>…</body>.".into());
    }
    for (tag, search) in [("<html>", "<html"), ("</html>", "</html>")] {
        if s.contains(search) && !t.contains(search) {
            return Some(format!(
                "Потерян фундаментальный тег {}. Ответ API поврежден.",
                tag.replace('<', "&lt;")
            ));
        }
    }
    None
}

fn balance(source: &str, target: &str) -> (Option<String>, String) {
    let (open, original) = p_balance(source);
    let (_, mut current) = p_balance(target);
    let mut html = target.to_owned();
    if original == 0 && current != 0 && open > 0 {
        let repaired = paragraphs::repair(&html);
        if p_balance(&repaired).1 == 0 {
            html = repaired;
            current = 0;
        }
    }
    let reason = (original != current).then(|| format!(
        "Нарушен баланс тегов <p> (в оригинале {original}, в переводе {current}). Возможно, потерян закрывающий тег."
    ));
    (reason, html)
}

#[derive(Default)]
struct Fingerprint {
    headings: [usize; 6],
    links: usize,
    lists: usize,
}

fn fingerprint(dom: &Fragment) -> Fingerprint {
    let mut result = Fingerprint::default();
    let headings = ["h1", "h2", "h3", "h4", "h5", "h6"];
    for id in dom.order(0) {
        let tag = name(&dom.nodes[id].kind);
        if let Some(i) = headings.iter().position(|&h| h == tag) {
            result.headings[i] += 1;
        } else if tag == "a" {
            result.links += 1;
        } else if matches!(tag, "ol" | "ul") {
            result.lists += 1;
        }
    }
    result
}

fn compare(source: &Fragment, target: &Fragment) -> Option<String> {
    let a = fingerprint(source);
    let b = fingerprint(target);
    for (i, (&x, &y)) in a.headings.iter().zip(&b.headings).enumerate() {
        if x != y && !(x == 0 && y == 1) {
            return Some(format!(
                "Несоответствие тегов <h{}>: {x} в оригинале vs {y} в переводе.",
                i + 1
            ));
        }
    }
    for (tag, x, y) in [("<a>", a.links, b.links), ("<ol/ul>", a.lists, b.lists)] {
        if x != y {
            return Some(format!(
                "Несоответствие тегов {tag}: {x} в оригинале vs {y} в переводе."
            ));
        }
    }
    None
}

fn compressed_ratio(html: &str) -> Option<f64> {
    if html.len() <= 500 {
        return None;
    }
    let mut encoder = ZlibEncoder::new(Vec::new(), Compression::default());
    encoder.write_all(html.as_bytes()).ok()?;
    let size = encoder.finish().ok()?.len();
    Some((html.len() as f64 - size as f64) / html.len() as f64)
}

fn heuristics(source: &Fragment, target: &Fragment, html: &str) -> Option<String> {
    if let Some(ratio) = compressed_ratio(html).filter(|ratio| *ratio > 0.90) {
        return Some(format!(
            "Аномально высокая степень сжатия ({:.1}%).",
            ratio * 100.0
        ));
    }
    let source_len = source.get_text(0).chars().count();
    let text = target.get_text(0);
    let target_len = text.chars().count();
    if source_len > 500 && (target_len as f64) < source_len as f64 / 8.0 {
        return Some("Ответ слишком короткий.".into());
    }
    if target_len > 100
        && !text
            .chars()
            .any(|c| matches!(c, 'А'..='Я' | 'а'..='я' | 'Ё' | 'ё'))
    {
        return Some("Ответ не содержит кириллицы.".into());
    }
    None
}

/// Return the (valid, reason, possibly repaired HTML) Python contract.
pub fn validate_structure(original: &str, translated: &str) -> (bool, String, String) {
    if trim(translated).is_empty() {
        return (
            false,
            "API вернуло пустой ответ.".into(),
            translated.to_owned(),
        );
    }
    let normalized = normalization::normalize(original);
    if let Some(reason) = fundamental(&normalized, translated) {
        return (false, reason, translated.to_owned());
    }
    let (reason, html) = balance(&normalized, translated);
    if let Some(reason) = reason {
        return (false, reason, html);
    }
    let source = Fragment::new(&normalized);
    let target = Fragment::new(&html);
    if let Some(reason) = compare(&source, &target).or_else(|| heuristics(&source, &target, &html))
    {
        return (false, reason, html);
    }
    (true, "OK".into(), html)
}
