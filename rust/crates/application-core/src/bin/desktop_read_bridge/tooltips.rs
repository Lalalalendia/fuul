//! Main table descriptions. Translator-team enrichment is a separate missing slice.
use super::{text, translating};
use fuul_application_core::desktop::ProjectMetrics;
use serde_json::Value;

fn title(row: &Value) -> String {
    let lifecycle_key = text(row, "lifecycle_status").to_ascii_lowercase();
    let lifecycle = match lifecycle_key.as_str() {
        "" | "active" => "Активный",
        "completed" => "Завершён",
        "archive" => "Архив",
        other => other,
    };
    let mut parts = vec![format!("Состояние: {lifecycle}")];
    if row["is_pinned"].as_i64().unwrap_or(0) != 0 {
        parts.insert(0, "Закреплена вверху списка".into());
    }
    if translating(row) {
        let status = match text(row, "status") {
            "translation_preparing" => "Подготовка перевода",
            "glossary_preparing" => "Подготовка глоссария",
            "glossary_running" => "Генерация глоссария",
            "" | "translation_running" => "Перевод",
            other => other,
        };
        parts.push(format!("Сейчас: {status}"));
    }
    if let Some(count) = row["source_chapter_count"].as_i64().filter(|n| *n > 0) {
        parts.push(format!("Source TOC: {count} глав"));
    }
    if !text(row, "rulate_site_status").is_empty() {
        parts.push(format!(
            "Состояние на Rulate: {}",
            text(row, "rulate_site_status")
        ));
    }
    parts.join("\n")
}

fn source(row: &Value, m: ProjectMetrics) -> String {
    let mut parts = Vec::new();
    let url = text(row, "source_url_display");
    let domain = text(row, "source_domain_display");
    let status = text(row, "source_discovery_status");
    if !url.is_empty() {
        parts.push(url.to_owned());
    }
    if !domain.is_empty() {
        parts.push(format!("Домен: {domain}"));
    }
    if m.source > 0 {
        parts.push(format!("TOC источника: {} глав", m.source));
    } else if !url.is_empty() {
        parts.push("TOC источника ещё не собран".into());
    }
    if !status.is_empty() && status != "found" {
        parts.push(format!("Статус поиска источника: {status}"));
    }
    parts.join("\n")
}

fn chapters(m: ProjectMetrics) -> String {
    if m.published == 0 {
        return "На Rulate пока нет сохранённого числа глав.".into();
    }
    let prefix = if m.complete() {
        "Все главы собраны локально"
    } else {
        "Локально собраны не все главы"
    };
    format!(
        "{prefix}: {} из {}.",
        m.synced.min(m.published),
        m.published
    )
}

fn progress(m: ProjectMetrics) -> (String, String) {
    if m.source == 0 {
        let missing = "У основного источника пока нет полного TOC.";
        return (missing.into(), missing.into());
    }
    (format!("Переведено: {} из {} глав ({}%).\nСчитаются только актуальные локальные переводы; факт выкладки на Rulate не учитывается.", m.translated,m.source,m.translated_percent),
     format!("Готовность: {} из {} глав ({}%).\nРасчёт: число глав в актуальном Rulate TOC к числу глав полного TOC основного источника.",m.published.min(m.source),m.source,m.readiness_percent))
}

fn buffer(m: ProjectMetrics) -> String {
    match (m.buffer_days,m.delayed_until) {
        (Some(days),Some(date)) => format!("Отложенных последних глав: {}\nПлановая дата последней главы: {}\nЗапас от сегодняшнего дня: {days} дн.",m.delayed_count,date.format("%d.%m.%Y %H:%M")),
        _ => "Нет известных отложенных глав с распознанной датой публикации.".into(),
    }
}

fn bookmarks(row: &Value) -> String {
    let Some(count) = row["rulate_bookmark_count"].as_i64() else {
        return "Закладки ещё не получены с Rulate. Обновите оглавление или метаданные.".into();
    };
    let mut value = format!("В закладках у {count} читателей.");
    if !text(row, "rulate_bookmark_checked_at").is_empty() {
        value.push_str(&format!(
            "\nПроверено: {}",
            text(row, "rulate_bookmark_checked_at")
        ));
    }
    value
}

pub(super) fn tooltips(row: &Value, m: ProjectMetrics, cover: bool) -> Vec<String> {
    let (translated, readiness) = progress(m);
    let cover_tip = if cover {
        format!(
            "Обложка собрана. Книга может участвовать в рекламе внутри своего Rulate-аккаунта.\n{}",
            text(row, "cover_url")
        )
    } else {
        "⚠ Обложка не собрана. Пока она отсутствует, книга автоматически исключена из рекламного пула. Обложка собирается при ближайшей Rulate-операции.".into()
    };
    vec![
        "".into(),
        title(row),
        cover_tip,
        chapters(m),
        "Двойной клик открывает карточку проекта".into(),
        source(row, m),
        translated,
        buffer(m),
        readiness,
        bookmarks(row),
    ]
}
