//! Only our explicitly marked separate fragment may be replaced. Legacy or
//! duplicate notices are ambiguous, and ordinary Rulate ads remain untouched.
use super::dom::Target;
use fuul_source_core::{advertising::EROLATE_MARKER, chapter_context::sha};
use serde_json::Value;

type Result<T> = std::result::Result<T, &'static str>;

pub(super) struct Edit {
    pub target: Target,
    pub action: &'static str,
    pub after: Vec<String>,
}

fn contents(rows: &[Value]) -> Result<Vec<&str>> {
    if rows.is_empty() || rows.len() > 512 {
        return Err("unsupported Erolate fragment count");
    }
    let mut total = 0usize;
    let mut result = Vec::new();
    for row in rows {
        let html = row["html"].as_str().ok_or("unresolved empty fragment")?;
        total = total.saturating_add(html.len());
        if total > 8 * 1024 * 1024 || html.trim().is_empty() {
            return Err("empty or oversized Erolate chapter layout");
        }
        result.push(html);
    }
    Ok(result)
}

fn marker(html: &str) -> bool {
    html.contains(EROLATE_MARKER)
        && html.contains("data-fca-erolate-migration")
        && html.contains("Переводы переехали на Erolate")
        && html.contains("https://erolate.org/book/")
}

fn candidate(html: &str) -> bool {
    let lower = html.to_lowercase();
    lower.contains(&EROLATE_MARKER.to_lowercase())
        || lower.contains("data-fca-erolate-migration")
        || (lower.contains("переводы переехали на erolate")
            && lower.contains("erolate.org/book/"))
}

fn position(rows: &[&str]) -> Result<Option<usize>> {
    let mut index = None;
    for (i, html) in rows.iter().enumerate() {
        if candidate(html) {
            if !marker(html) || index.replace(i).is_some() {
                return Err("ambiguous or duplicate Erolate notice");
            }
        }
    }
    Ok(index)
}

pub(super) fn plan(rows: &[Value], html: &str, prior: &[String]) -> Result<Edit> {
    if !marker(html) || html.len() > 64 * 1024 {
        return Err("invalid generated Erolate notice");
    }
    let before = contents(rows)?;
    let mut after = before.iter().map(|s| sha(s)).collect::<Vec<_>>();
    let (target, action) = if let Some(i) = position(&before)? {
        let action = if before[i] == html {
            "unchanged"
        } else {
            // A marker inside an otherwise unrelated story fragment is not
            // sufficient evidence that the whole fragment may be replaced.
            if !prior.contains(&sha(before[i])) {
                return Err("existing Erolate notice is not an exact previously verified fragment");
            }
            if rows[i]["edit"] != 1 {
                return Err("Erolate notice lacks a unique edit control");
            }
            "replace"
        };
        after[i] = sha(html);
        (Target::Existing(i), action)
    } else {
        let i = before.len() - 1;
        if rows[i]["add"] != 1 || before.len() == 512 {
            return Err("no unique separate-fragment append control");
        }
        after.push(sha(html));
        (Target::Append(i), "create")
    };
    Ok(Edit {
        target,
        action,
        after,
    })
}

pub(super) fn confirmed(rows: &[Value], html: &str) -> Result<Vec<String>> {
    let found = contents(rows)?;
    let index = position(&found)?.ok_or("Erolate notice missing after reload")?;
    if found[index] != html {
        return Err("saved Erolate notice HTML differs");
    }
    Ok(found.iter().map(|s| sha(s)).collect())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn row(html: &str) -> Value {
        json!({"html":html,"add":1,"edit":1,"arrow":0})
    }

    fn notice(title: &str) -> String {
        format!(
            "<!-- {EROLATE_MARKER} --><div data-fca-erolate-migration=\"{EROLATE_MARKER}\">\
             Переводы переехали на Erolate <a href=\"https://erolate.org/book/1/?ref=326\">{title}</a></div>"
        )
    }

    #[test]
    fn append_replace_and_exact_readback_preserve_every_other_fragment() {
        let old = notice("Old");
        let new = notice("New");
        let original = vec![
            row("Story"),
            row("<!-- FULL_CYCLE_PROJECT_ADS_V1 -->ordinary"),
        ];
        let edit = plan(&original, &new, &[]).unwrap();
        assert_eq!(edit.target, Target::Append(1));
        assert_eq!(edit.action, "create");
        let mut after = original.clone();
        after.push(row(&new));
        assert_eq!(confirmed(&after, &new).unwrap(), edit.after);
        after[0] = row("Changed story");
        assert_ne!(confirmed(&after, &new).unwrap(), edit.after);
        let before = vec![row("Story"), row(&old), row("Epilogue")];
        assert!(plan(&before, &new, &[]).is_err());
        let edit = plan(&before, &new, &[sha(&old)]).unwrap();
        assert_eq!(edit.target, Target::Existing(1));
        assert_eq!(edit.action, "replace");
        let saved = vec![row("Story"), row(&new), row("Epilogue")];
        assert_eq!(confirmed(&saved, &new).unwrap(), edit.after);
        assert_eq!(plan(&saved, &new, &[]).unwrap().action, "unchanged");
    }

    #[test]
    fn unknown_legacy_duplicate_and_incomplete_layout_fail_closed() {
        let new = notice("New");
        assert!(plan(&[row(&new), row(&new)], &new, &[]).is_err());
        assert!(plan(
            &[row("Переводы переехали на Erolate erolate.org/book/1")],
            &new,
            &[]
        )
        .is_err());
        assert!(plan(&[json!({"html":null,"add":1})], &new, &[]).is_err());
        assert!(plan(&[json!({"html":"story","add":2})], &new, &[]).is_err());
        let mixed = format!("<p>Story must survive.</p>{new}");
        assert!(plan(&[row(&mixed)], &new, &[sha(&new)]).is_err());
        assert!(confirmed(&[row("Story")], &new).is_err());
    }
}
