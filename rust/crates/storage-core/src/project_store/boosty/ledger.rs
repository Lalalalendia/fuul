//! Read-only, atomic UTF-8 BOM ledger export.
use super::csv;

use crate::{project_store::ProjectStore, Result};
use fuul_source_core::file_identity::atomic_output;
use serde_json::Value;
use std::{
    io::{BufWriter, Write},
    path::Path,
};

const FIELDS: [&str; 14] = [
    "Книга",
    "Аккаунт Rulate",
    "Rulate ID",
    "Готовых глав",
    "Не подтверждено на Boosty",
    "Часть",
    "Главы",
    "Заголовок",
    "Статус",
    "Дата",
    "Ссылка на Boosty",
    "Источник",
    "Подтверждение",
    "Ошибка / комментарий",
];

fn field(row: &Value, key: &str) -> String {
    match &row[key] {
        Value::String(s) => s.clone(),
        Value::Number(n) => n.to_string(),
        _ => String::new(),
    }
}

fn base(book: &Value, detail: &Value) -> Vec<String> {
    vec![
        field(book, "title"),
        field(book, "rulate_account"),
        field(book, "rulate_book_id"),
        detail["ready"].as_array().map_or(0, Vec::len).to_string(),
        detail["not_on_boosty"]
            .as_array()
            .map_or(0, Vec::len)
            .to_string(),
    ]
}

fn post_fields(post: &Value, external: bool) -> Vec<String> {
    let (state, method, origin, comment) = if external {
        (
            "publication_state",
            "confirmation_status",
            "Добавлено вручную",
            "notes",
        )
    } else {
        ("status", "confirmation_method", "Программа", "last_error")
    };
    let mut status = field(post, state);
    let mut confirmation = field(post, method);
    if confirmation.is_empty() {
        if !external && matches!(status.as_str(), "published" | "scheduled") {
            status.push_str(" (старый статус, требует проверки)");
        }
        confirmation = "не подтверждено".into();
    }
    vec![
        field(post, "part_number"),
        format!(
            "{}–{}",
            field(post, "first_chapter_index"),
            field(post, "last_chapter_index")
        ),
        field(post, "title"),
        status,
        field(post, "scheduled_at"),
        field(post, "remote_url"),
        origin.into(),
        confirmation,
        field(post, comment),
    ]
}

fn write_book(out: &mut impl Write, book: &Value, detail: &Value) -> Result<usize> {
    let prefix = base(book, detail);
    let mut count = 0;
    for (key, external) in [("post_rows", false), ("external_rows", true)] {
        for post in detail[key].as_array().ok_or("missing Boosty ledger rows")? {
            let mut cells = prefix.clone();
            cells.extend(post_fields(post, external));
            csv::row(out, cells.iter().map(String::as_str))?;
            count += 1;
        }
    }
    if count == 0 {
        let mut cells = prefix;
        cells.resize(FIELDS.len(), String::new());
        csv::row(out, cells.iter().map(String::as_str))?;
        count = 1;
    }
    Ok(count)
}

impl ProjectStore {
    /// Filter by Rulate owner, not the shared Boosty creator. No post body read.
    pub fn export_boosty_ledger(
        &self,
        target: &Path,
        rulate_account: Option<i64>,
    ) -> Result<usize> {
        if !target
            .extension()
            .and_then(|s| s.to_str())
            .is_some_and(|s| s.eq_ignore_ascii_case("csv"))
        {
            return Err("choose a .csv destination".into());
        }
        let tx = self.conn.unchecked_transaction()?;
        let books = self.boosty_book_summaries(rulate_account)?;
        let mut count = 0usize;
        atomic_output(target, |file| {
            let mut out = BufWriter::new(file);
            out.write_all(b"\xef\xbb\xbf")?;
            csv::row(&mut out, FIELDS)?;
            for book in &books {
                let pid = book["project_id"]
                    .as_i64()
                    .ok_or("invalid ledger project")?;
                let detail = self.detail_in_snapshot(pid, None)?;
                count += write_book(&mut out, book, &detail)?;
            }
            out.flush()?;
            out.get_ref().sync_all()?;
            Ok(())
        })?;
        tx.commit()?;
        Ok(count)
    }
}
