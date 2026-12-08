//! ZIP v1 codec and source/translation import plan.
use crate::{
    book_text::{read_member, trim, Result},
    exchange_common::{
        archive_matches, chosen_rows, domain, fallback, field, flag, num, plan, put, sha,
        validate_index, validate_kind, working, ZIP_FORMAT,
    },
    file_identity::atomic_output,
    ready_translation::text_to_html,
};
use serde_json::{json, Value};
use std::{
    collections::HashSet,
    fs::{self, File},
    path::Path,
};
use zip::{ZipArchive, ZipWriter};

const README_SOURCE:&str="full_cycle_app — экспорт собранных исходников\n\nchapters/*.txt  — рабочая версия главы. Эти файлы можно редактировать перед реимпортом.\noriginal/*.txt  — parser-original, сохранённый отдельно для точного восстановления.\nmanifest.json   — привязка файлов к номерам глав и источнику. Не переименовывайте файлы без правки manifest.\n\nЕсли chapters/*.txt был изменён, при реимпорте он станет edited-копией, а существующий перевод главы будет помечен stale.\n";
const README_TRANSLATION:&str="full_cycle_app — экспорт переводов\n\nchapters/*.txt  — основной редактируемый текст перевода.\nhtml/*.html     — HTML-снимок перевода для точного восстановления форматирования.\nmanifest.json   — привязка файлов к номерам глав и источнику. Не переименовывайте файлы без правки manifest.\n\nЕсли chapters/*.txt был изменён, при реимпорте TXT считается authoritative, а HTML будет пересобран из нового текста.\nНеизменённые главы сохраняют исходный translation status; внешне изменённые становятся edited.\n";

pub fn export_zip(
    path: &Path,
    project: &Value,
    source: &Value,
    kind: &str,
    rows: &[Value],
    created: &str,
) -> Result<Value> {
    let rows = chosen_rows(rows, kind, false)?;
    let mut manifest = json!({"format":ZIP_FORMAT,"version":1,"kind":kind,"created_at":created,
        "project":{"id":num(project,"id"),"title":field(project,"title_ru"),"rulate_book_id":num(project,"rulate_book_id")},
        "source":{"id":num(source,"id"),"source_url":field(source,"source_url"),"domain":domain(source),"external_book_id":field(source,"external_book_id")},"chapters":[]});
    if let Some(p) = path.parent().filter(|p| !p.as_os_str().is_empty()) {
        fs::create_dir_all(p)?;
    }
    atomic_output(path, |file| {
        let mut z = ZipWriter::new(file);
        put(
            &mut z,
            "README.txt",
            if kind == "source" {
                README_SOURCE.as_bytes()
            } else {
                README_TRANSLATION.as_bytes()
            },
        )?;
        let mut items = Vec::new();
        for row in &rows {
            let i = num(row, "chapter_index");
            let text_file = format!("chapters/{i:06}.txt");
            let mut base = json!({"chapter_index":i,"chapter_title":field(row,"chapter_title"),"chapter_url":field(row,"chapter_url")});
            let fields = if kind == "source" {
                let (working, had_edited, had_normalized) = working(row);
                let original = field(row, "source_text");
                let original_file = format!("original/{i:06}.txt");
                put(&mut z, &text_file, working.as_bytes())?;
                put(&mut z, &original_file, original.as_bytes())?;
                json!({"working_file":text_file,"original_file":original_file,"working_sha256":sha(working),"original_sha256":sha(original),"had_edited_copy":had_edited,"had_normalized_copy":had_normalized,"normalization_status":field(row,"normalization_status"),"normalization_meta_json":fallback(field(row,"normalization_meta_json"),"{}"),"normalized_at":field(row,"normalized_at")})
            } else {
                let text = field(row, "translated_text");
                let html = field(row, "translated_html");
                let html_file = format!("html/{i:06}.html");
                put(&mut z, &text_file, text.as_bytes())?;
                if !html.is_empty() {
                    put(&mut z, &html_file, html.as_bytes())?;
                }
                json!({"translation_status":field(row,"translation_status"),"translation_edited_at":field(row,"translation_edited_at"),"translation_source_hash":field(row,"translation_source_hash"),"text_file":text_file,"html_file":if html.is_empty(){""}else{&html_file},"text_sha256":sha(text),"html_sha256":if html.is_empty(){String::new()}else{sha(html)}})
            };
            base.as_object_mut()
                .unwrap()
                .extend(fields.as_object().unwrap().clone());
            items.push(base);
        }
        manifest["chapter_count"] = json!(items.len());
        manifest["chapters"] = json!(items);
        put(
            &mut z,
            "manifest.json",
            &serde_json::to_vec_pretty(&manifest)?,
        )?;
        z.finish()?.sync_all()?;
        Ok(())
    })?;
    Ok(manifest)
}
pub fn inspect_zip(path: &Path) -> Result<Value> {
    let mut zip = ZipArchive::new(File::open(path)?)?;
    let manifest: Value = serde_json::from_slice(&read_member(&mut zip, "manifest.json")?)?;
    if field(&manifest, "format") != ZIP_FORMAT || num(&manifest, "version") != 1 {
        return Err("Неподдерживаемый архив обмена".into());
    }
    validate_kind(field(&manifest, "kind"))?;
    if !manifest["chapters"]
        .as_array()
        .is_some_and(|a| !a.is_empty())
    {
        return Err("В архиве нет глав".into());
    }
    Ok(manifest)
}
fn read_text(z: &mut ZipArchive<File>, member: &str) -> Result<String> {
    if trim(member).is_empty() {
        return Err("Missing archive member".into());
    }
    Ok(String::from_utf8(read_member(z, trim(member))?)?)
}
pub fn plan_zip(path: &Path, source: &Value, edited_at: &str) -> Result<Value> {
    let m = inspect_zip(path)?;
    let kind = field(&m, "kind");
    let same = archive_matches(&m, source);
    let mut z = ZipArchive::new(File::open(path)?)?;
    let mut seen = HashSet::new();
    let mut rows = Vec::new();
    for item in m["chapters"].as_array().unwrap() {
        let index = num(item, "chapter_index");
        validate_index(index, &mut seen)?;
        let mut base = json!({"chapter_index":index,"chapter_title":field(item,"chapter_title"),"chapter_url":field(item,"chapter_url")});
        let fields = if kind == "source" {
            let work = read_text(&mut z, field(item, "working_file"))?;
            let original = read_text(&mut z, field(item, "original_file"))?;
            if trim(&work).is_empty() && trim(&original).is_empty() {
                return Err("Оба source-текста пусты".into());
            }
            let h = field(item, "working_sha256");
            let changed = !h.is_empty() && sha(&work) != h;
            let edited = if changed || flag(item, "had_edited_copy") {
                work.as_str()
            } else {
                ""
            };
            let normalized = if flag(item, "had_normalized_copy") && edited.is_empty() {
                work.as_str()
            } else {
                ""
            };
            json!({"source_text":original,"normalized_source_text":normalized,"edited_source_text":edited,"normalization_status":if normalized.is_empty(){""}else{field(item,"normalization_status")},"normalization_meta_json":if normalized.is_empty(){"{}"}else{fallback(field(item,"normalization_meta_json"),"{}")},"normalized_at":if normalized.is_empty(){""}else{field(item,"normalized_at")}})
        } else {
            let text = read_text(&mut z, field(item, "text_file"))?;
            if trim(&text).is_empty() {
                return Err("Перевод пуст".into());
            }
            let h = field(item, "text_sha256");
            let changed = !h.is_empty() && sha(&text) != h;
            let member = trim(field(item, "html_file"));
            let mut html = String::new();
            let mut html_changed = false;
            if !member.is_empty() {
                html = read_text(&mut z, member)?;
                let h = field(item, "html_sha256");
                html_changed = !h.is_empty() && sha(&html) != h;
            }
            if changed || html.is_empty() {
                html = text_to_html(&text);
            }
            let external = changed || html_changed;
            let archived = field(item, "translation_status");
            let status = if external {
                "edited"
            } else if matches!(archived, "translated" | "edited" | "stale") {
                archived
            } else {
                "translated"
            };
            json!({"translated_text":text,"translated_html":html,"translation_status":status,"translation_source_hash":if same&&!external{field(item,"translation_source_hash")}else{""},"translation_edited_at":if external{edited_at}else if status=="edited"{field(item,"translation_edited_at")}else{""}})
        };
        base.as_object_mut()
            .unwrap()
            .extend(fields.as_object().unwrap().clone());
        rows.push(base);
    }
    Ok(plan(kind, same, rows))
}
