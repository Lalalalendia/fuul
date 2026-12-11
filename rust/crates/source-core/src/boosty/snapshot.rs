//! Convert an already collected Rulate snapshot into temporary ready rows.
use crate::{
    advertising::{looks_like_ad, MARKER},
    book_text::{trim, Result},
    chapter_numbers::extract_chapter_number_smart,
    html_dom::{name, Fragment, Kind},
};
use serde_json::{json, Value};
use std::collections::HashSet;

fn field<'a>(row: &'a Value, key: &str) -> &'a str {
    row[key].as_str().unwrap_or("")
}

fn chapter_index(row: &Value, ordinal: usize, title: &str) -> Result<i64> {
    let explicit = row["chapter_number"].as_i64().unwrap_or(0);
    if explicit > 0 {
        return Ok(explicit);
    }
    let fallback = row["toc_order"]
        .as_i64()
        .filter(|n| *n != 0)
        .unwrap_or(i64::try_from(ordinal)?);
    Ok(extract_chapter_number_smart(title)?
        .filter(|n| *n != 0)
        .unwrap_or(fallback))
}

fn remove_service_nodes(tree: &mut Fragment) {
    for node in &mut tree.nodes {
        if matches!(
            name(&node.kind),
            "script" | "style" | "noscript" | "template"
        ) {
            node.removed = true;
        }
    }
}

fn remove_ads(tree: &mut Fragment) {
    let marker = MARKER.to_lowercase();
    for id in 1..tree.nodes.len() {
        if !tree.in_tree(id, 0) {
            continue;
        }
        let marked =
            matches!(&tree.nodes[id].kind, Kind::Comment(s) if s.to_lowercase().contains(&marker));
        if marked {
            if let Some(next) = tree.siblings_tag(id, false) {
                if matches!(name(&tree.nodes[next].kind), "div" | "table") {
                    tree.nodes[next].removed = true;
                }
            }
            tree.nodes[id].removed = true;
        }
    }
    for id in 1..tree.nodes.len() {
        if name(&tree.nodes[id].kind) == "table"
            && tree.in_tree(id, 0)
            && looks_like_ad(&tree.markup(id))
        {
            tree.nodes[id].removed = true;
        }
    }
}

fn remove_title(tree: &mut Fragment, index: i64, title: &str) -> Result<()> {
    if let Some(id) = tree.first(0, &["h1", "h2", "h3", "h4", "h5", "h6"]) {
        let heading = tree.text(id, " ");
        if heading == title || extract_chapter_number_smart(&heading)? == Some(index) {
            tree.nodes[id].removed = true;
        }
    }
    if let Some(id) = tree.first(0, &["p"]) {
        if tree.text(id, " ") == title {
            tree.nodes[id].removed = true;
        }
    }
    Ok(())
}

fn escape(text: &str) -> String {
    text.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
        .replace('\'', "&#x27;")
}

fn ready(row: &Value, ordinal: usize, start: i64) -> Result<Option<Value>> {
    let title = trim(field(row, "chapter_title"));
    let index = chapter_index(row, ordinal, title)?;
    if index < start {
        return Ok(None);
    }
    let title = if title.is_empty() {
        format!("Глава {index}")
    } else {
        title.to_owned()
    };
    let mut tree = Fragment::new(field(row, "chapter_html"));
    remove_service_nodes(&mut tree);
    remove_ads(&mut tree);
    remove_title(&mut tree, index, &title)?;
    let plain = tree.text(0, "\n");
    let prefix = format!("{title}\n");
    let body = trim(plain.strip_prefix(&prefix).unwrap_or(&plain));
    if body.is_empty() {
        return Ok(None);
    }
    Ok(Some(json!({
        "chapter_index":index,"chapter_title":title,
        "translated_text":format!("{title}\n\n{body}"),
        "translated_html":format!("<h2>{}</h2>{}",escape(&title),tree.html()),
        "translated_text_len":body.chars().count(),"translation_status":"edited"
    })))
}

/// No original rows are modified. Duplicate ready numbers are errors, never
/// resolved by overwriting a chapter with another remote chapter.
pub fn rulate_ready_chapters(rows: &[Value], start: i64) -> Result<Vec<Value>> {
    if start <= 0 {
        return Err("invalid Boosty chapter start".into());
    }
    let mut result = Vec::new();
    let mut seen = HashSet::new();
    for (offset, row) in rows.iter().enumerate() {
        if let Some(row) = ready(row, offset + 1, start)? {
            let index = row["chapter_index"]
                .as_i64()
                .ok_or("missing chapter index")?;
            if !seen.insert(index) {
                return Err("duplicate ready Rulate chapter number".into());
            }
            result.push(row);
        }
    }
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn marked_ads_and_duplicate_prologue_removed_without_mutating_snapshot() {
        let rows = vec![json!({
            "chapter_number":1,"chapter_title":"Пролог",
            "chapter_html":format!("<p>Пролог</p><p>Текст пролога.</p><!--{MARKER}--><div>Реклама</div><script>noise</script>")
        })];
        let before = rows.clone();
        let ready = rulate_ready_chapters(&rows, 1).unwrap();
        assert_eq!(ready[0]["translated_text"], "Пролог\n\nТекст пролога.");
        assert_eq!(
            ready[0]["translated_html"],
            "<h2>Пролог</h2><p>Текст пролога.</p>"
        );
        assert_eq!(rows, before);
    }

    #[test]
    fn remote_number_fallback_and_duplicate_guard() {
        let row = json!({"chapter_number":null,"chapter_title":"Глава 301","toc_order":1,"chapter_html":"<h2>Глава 301</h2><p>Текст</p>"});
        assert_eq!(
            rulate_ready_chapters(&[row.clone()], 301).unwrap()[0]["chapter_index"],
            301
        );
        assert!(rulate_ready_chapters(&[row.clone()], 302)
            .unwrap()
            .is_empty());
        assert!(rulate_ready_chapters(&[row.clone(), row], 1).is_err());
    }
}
