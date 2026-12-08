//! Catalog funnel and next-action labels; original priority order.
use super::catalog_model::{field, num};
use crate::Result;
use serde_json::{json, Value};
use std::collections::BTreeMap;

pub(super) fn set_funnel(
    row: &mut Value,
    choices: &BTreeMap<(String, String, i64), Value>,
) -> Result<()> {
    let pid = num(row, "project_id");
    let bid = num(row, "china_book_id");
    let selection = if pid > 0 {
        choices.get(&("project".into(), String::new(), pid))
    } else if bid > 0 && !field(row, "catalog").is_empty() {
        choices.get(&(
            field(row, "catalog").into(),
            field(row, "catalog_db_path").into(),
            bid,
        ))
    } else {
        None
    };
    let selection = selection.filter(|s| {
        if pid == 0
            && (field(s, "catalog_created_at") != field(row, "catalog_created_at")
                || field(s, "catalog_cn_title") != field(row, "catalog_cn_title"))
        {
            row["needs_review"] = json!(true);
            false
        } else {
            true
        }
    });
    let explicit = selection.map(|s| field(s, "stage")).unwrap_or("");
    let stage = if pid > 0 {
        if field(row, "lifecycle_status") == "active" {
            "active"
        } else if matches!(explicit, "found" | "selected" | "excluded" | "paused") {
            explicit
        } else {
            "paused"
        }
    } else if !explicit.is_empty() {
        explicit
    } else {
        match field(row, "rulate_status") {
            "taken" => "excluded",
            "mine" => "selected",
            _ => "found",
        }
    };
    let label = match stage {
        "found" => "Найдена",
        "selected" => "Отобрана",
        "active" => "Активная",
        "excluded" => "Не наша",
        "paused" => "Отложена",
        _ => return Err("invalid funnel stage".into()),
    };
    row["funnel_stage"] = json!(stage);
    row["funnel_explicit"] = json!(explicit);
    row["funnel_label"] = json!(label);
    let review = row["needs_review"].as_bool().unwrap_or(false);
    let life = field(row, "lifecycle_status");
    let status = field(row, "rulate_status");
    let next = next_action(row, pid, stage, review, life, status);
    let state = state_label(pid, review, life, status);
    row["next_action"] = json!(next);
    row["state_label"] = json!(state);
    Ok(())
}

fn next_action(
    row: &Value,
    pid: i64,
    stage: &str,
    review: bool,
    life: &str,
    status: &str,
) -> &'static str {
    if stage == "excluded" {
        "Не наша"
    } else if stage == "paused" {
        "Отложена"
    } else if stage == "selected" && pid > 0 {
        "Перевести в активные"
    } else if stage == "found" && pid > 0 {
        "Выбрать этап"
    } else if life == "archive" {
        "Архив"
    } else if review {
        "Сверить связи книг"
    } else if pid == 0 {
        match status {
            "taken" => "Не наша — архив",
            "unknown" => "Проверить регистрацию",
            _ => "Привязать к Rulate",
        }
    } else if matches!(field(row, "catalog"), "standalone" | "external")
        && row["source_linked"] != json!(true)
    {
        "Подключить оглавление China Manager"
    } else if num(row, "collected") == 0 {
        "Собрать главы"
    } else if num(row, "translated") < num(row, "collected") {
        "Перевести главы"
    } else {
        "Проверить публикацию"
    }
}

fn state_label(pid: i64, review: bool, life: &str, status: &str) -> &'static str {
    if review {
        "Спорные связи"
    } else if life == "archive" {
        "Архив"
    } else if life == "completed" {
        "Завершена"
    } else if pid > 0 {
        "В работе"
    } else {
        match status {
            "mine" => "Наша, без проекта",
            "free" => "Свободна",
            "taken" => "Не наша",
            _ => "Не проверена",
        }
    }
}
