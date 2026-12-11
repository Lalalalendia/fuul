//! Presentation-only diagnostics for the two original project-card TOCs.
use crate::{
    text_whitespace::{py_space, trim},
    translation_unicode::{casefold, nfkc},
};
use regex::Regex;
use serde_json::{json, Value};
use std::{collections::BTreeMap, sync::OnceLock};

fn title(row: &Value) -> &str {
    row["chapter_title"].as_str().unwrap_or("")
}

pub fn sort_key(text: &str) -> String {
    casefold(trim(text))
}

fn issue_row(issues: &mut Vec<Vec<String>>, index: usize, message: &str) {
    if !issues[index].iter().any(|v| v == message) {
        issues[index].push(message.to_owned());
    }
}

pub fn rulate_numbering(rows: &mut [Value]) -> Value {
    static MALFORMED: OnceLock<Regex> = OnceLock::new();
    let pattern = MALFORMED.get_or_init(|| Regex::new(r"(?i)^глава\b").unwrap());
    let mut messages = vec![Vec::new(); rows.len()];
    let mut issues = Vec::new();
    let mut counts = [0usize; 4];
    let mut numbered = 0;
    let mut first = BTreeMap::new();
    let mut previous: Option<i64> = None;
    for (index, row) in rows.iter_mut().enumerate() {
        let Some(object) = row.as_object_mut() else {
            continue;
        };
        object.remove("numbering_issue");
        object.remove("numbering_severity");
        let value = &row["chapter_number"];
        if value.is_null() {
            if pattern.is_match(trim(title(row))) {
                let message = format!(
                    "Не удалось распознать номер в заголовке: {}",
                    trim(title(row))
                );
                issue_row(&mut messages, index, &message);
                issues.push(message);
                counts[3] += 1;
            }
            continue;
        }
        let Some(number) = value
            .as_i64()
            .or_else(|| value.as_str().and_then(|v| trim(v).parse::<i64>().ok()))
            .filter(|&v| v > 0)
        else {
            continue;
        };
        numbered += 1;
        if let Some(&first_index) = first.get(&number) {
            let message = format!("Дубликат номера главы {number}");
            issue_row(&mut messages, first_index, &message);
            issue_row(&mut messages, index, &message);
            issues.push(message);
            counts[1] += 1;
        } else {
            first.insert(number, index);
        }
        if let Some(prev) = previous {
            if number > prev.saturating_add(1) {
                let from = prev + 1;
                let to = number - 1;
                let missing = if from == to {
                    from.to_string()
                } else {
                    format!("{from}–{to}")
                };
                let message = format!(
                    "Пропуск нумерации: после {prev} идёт {number}; отсутствует {missing}"
                );
                issue_row(&mut messages, index, &message);
                issues.push(message);
                counts[0] += 1;
            } else if number < prev {
                let message = format!("Нумерация идёт назад: {prev} → {number}");
                issue_row(&mut messages, index, &message);
                issues.push(message);
                counts[2] += 1;
            }
        }
        previous = Some(number);
    }
    for (row, messages) in rows.iter_mut().zip(messages) {
        if !messages.is_empty() {
            row["numbering_issue"] = json!(messages.join("\n"));
            row["numbering_severity"] = json!("error");
        }
    }
    let label = if !issues.is_empty() {
        let parts = ["пропуски", "дубли", "назад", "без номера"]
            .iter()
            .zip(counts)
            .filter(|(_, count)| *count > 0)
            .map(|(name, count)| format!("{name}: {count}"))
            .collect::<Vec<_>>()
            .join(" · ");
        format!("⚠ Нумерация Rulate: нарушений {} · {parts}", issues.len())
    } else if rows.is_empty() {
        "Нумерация Rulate: —".to_owned()
    } else {
        format!("✅ Нумерация Rulate без нарушений · проверено номерных глав: {numbered}")
    };
    json!({
        "label": label, "tooltip": issues.join("\n"), "issue_count": issues.len(),
        "severity": if !issues.is_empty() {"error"} else if rows.is_empty() {"neutral"} else {"ok"}
    })
}

pub fn source_titles(rows: &mut [Value]) -> Value {
    let mut groups = BTreeMap::<String, Vec<usize>>::new();
    for (index, row) in rows.iter_mut().enumerate() {
        if let Some(object) = row.as_object_mut() {
            object.remove("duplicate_title_issue");
            object.remove("duplicate_title_group");
        }
        let text = nfkc(title(row));
        let key = casefold(
            &text
                .split(py_space)
                .filter(|part| !part.is_empty())
                .collect::<Vec<_>>()
                .join(" "),
        );
        if !key.is_empty() {
            groups.entry(key).or_default().push(index);
        }
    }
    let mut duplicates = groups
        .into_values()
        .filter(|group| group.len() > 1)
        .collect::<Vec<_>>();
    duplicates.sort_by_key(|group| group[0]);
    let mut messages = Vec::new();
    let mut affected = 0;
    for group in duplicates {
        let name = trim(title(&rows[group[0]]));
        let indexes = group
            .iter()
            .map(|&i| {
                rows[i]["chapter_index"]
                    .as_i64()
                    .filter(|&v| v != 0)
                    .unwrap_or(i as i64 + 1)
            })
            .collect::<Vec<_>>();
        let list = indexes
            .iter()
            .map(|i| format!("#{i}"))
            .collect::<Vec<_>>()
            .join(", ");
        let message = format!("Одинаковое название «{name}»: {list}");
        for index in group {
            rows[index]["duplicate_title_issue"] = json!(message);
            rows[index]["duplicate_title_group"] = json!(indexes);
            affected += 1;
        }
        messages.push(message);
    }
    let label = if !messages.is_empty() {
        format!(
            "⚠ Одинаковые названия глав: {} групп · затронуто {affected} глав",
            messages.len()
        )
    } else if rows.is_empty() {
        "Проверка TOC: —".into()
    } else {
        format!("✅ Названия глав уникальны · проверено: {}", rows.len())
    };
    json!({
        "label": label, "tooltip": messages.join("\n"), "issue_count": messages.len(),
        "affected_rows": affected,
        "severity": if !messages.is_empty() {"warn"} else if rows.is_empty() {"neutral"} else {"ok"}
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn original_numbering_with_special_rows_duplicates_backwards_and_gaps() {
        let mut rows = vec![
            json!({"chapter_number":2}),
            json!({"chapter_title":"Пролог"}),
            json!({"chapter_number":4}),
            json!({"chapter_number":4}),
            json!({"chapter_number":3}),
            json!({"chapter_title":"ГЛАВА без номера"}),
        ];
        let result = rulate_numbering(&mut rows);
        assert_eq!(result["issue_count"], 4);
        assert_eq!(
            result["label"],
            "⚠ Нумерация Rulate: нарушений 4 · пропуски: 1 · дубли: 1 · назад: 1 · без номера: 1"
        );
        assert!(rows[1]["numbering_issue"].is_null());
        assert!(
            rows[2]["numbering_issue"]
                .as_str()
                .unwrap()
                .contains("Дубликат номера главы 4")
        );
        assert!(rows[5]["numbering_issue"].as_str().is_some());
        assert_eq!(rulate_numbering(&mut [])["severity"], "neutral");
    }

    #[test]
    fn source_title_nfkc_whitespace_casefold_preserves_original_text() {
        let mut rows = vec![
            json!({"chapter_index":2,"chapter_title":" Ｓtraße　 ２ "}),
            json!({"chapter_index":4,"chapter_title":"strasse 2"}),
            json!({"chapter_index":7,"chapter_title":"其他"}),
        ];
        let result = source_titles(&mut rows);
        assert_eq!(result["issue_count"], 1);
        assert_eq!(result["affected_rows"], 2);
        assert_eq!(rows[0]["duplicate_title_group"], json!([2, 4]));
        assert_eq!(rows[0]["chapter_title"], " Ｓtraße　 ２ ");
        assert!(rows[2]["duplicate_title_issue"].is_null());
        assert_eq!(sort_key(" Straße "), "strasse");
    }
}
