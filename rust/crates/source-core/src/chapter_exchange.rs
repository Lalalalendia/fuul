//! Native full_cycle_app v1 chapter exchange. File codec and import planning,
//! not a database writer. The storage layer applies a validated batch.
use crate::{
    book_text::{lf, read_member, trim, xml_string, Result},
    file_identity::atomic_output,
    ready_translation::text_to_html,
};
use regex::Regex;
use roxmltree::{Document, Node};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    collections::{HashMap, HashSet},
    fs::{self, File},
    io::Write,
    path::Path,
    sync::OnceLock,
};
use zip::{write::SimpleFileOptions, CompressionMethod, ZipArchive, ZipWriter};

const W: &str = "http://schemas.openxmlformats.org/wordprocessingml/2006/main";
pub const DOCX_FORMAT: &str = "full_cycle_app.chapter_exchange.docx";
pub const ZIP_FORMAT: &str = "full_cycle_app.chapter_exchange";
fn field<'a>(v: &'a Value, k: &str) -> &'a str {
    v[k].as_str().unwrap_or("")
}
fn num(v: &Value, k: &str) -> i64 {
    v[k].as_i64().unwrap_or(0)
}
fn flag(v: &Value, k: &str) -> bool {
    v[k].as_bool().unwrap_or(false)
}
fn fallback<'a>(s: &'a str, d: &'a str) -> &'a str {
    if s.is_empty() {
        d
    } else {
        s
    }
}
fn domain(v: &Value) -> &str {
    fallback(field(v, "domain"), field(v, "source_domain"))
}
fn sha(s: &str) -> String {
    format!("{:x}", Sha256::digest(s.as_bytes()))
}
pub fn source_hash(source: &Value) -> String {
    let d = trim(domain(source)).to_lowercase();
    sha(&format!(
        "{}\n{}",
        d.strip_prefix("www.").unwrap_or(&d),
        trim(field(source, "external_book_id"))
    ))[..20]
        .to_owned()
}
pub fn document_matches(info: &Value, source: &Value) -> bool {
    let expected = trim(field(info, "source_identity_hash")).to_lowercase();
    expected.is_empty() || expected == source_hash(source)
}
fn domain_key(v: &Value) -> String {
    let s = domain(v).to_lowercase();
    s.strip_prefix("www.").unwrap_or(&s).to_owned()
}
pub fn archive_matches(manifest: &Value, source: &Value) -> bool {
    let a = &manifest["source"];
    let (a_d, b_d) = (domain_key(a), domain_key(source));
    let (a_e, b_e) = (
        field(a, "external_book_id"),
        field(source, "external_book_id"),
    );
    (a_d.is_empty() || b_d.is_empty() || a_d == b_d)
        && (a_e.is_empty() || b_e.is_empty() || a_e == b_e)
}
pub fn suggested_name(project: &str, domain: &str, kind: &str, docx: bool) -> String {
    static RE: OnceLock<Regex> = OnceLock::new();
    let re = RE.get_or_init(|| Regex::new(r#"[<>:"/\\|?*\x00-\x1f]+"#).unwrap());
    let safe = |s: &str, d: &str| {
        let v = re.replace_all(s, "_");
        let v = v
            .trim_matches([' ', '.', '_'])
            .chars()
            .take(120)
            .collect::<String>();
        if v.is_empty() {
            d.to_owned()
        } else {
            v
        }
    };
    format!(
        "{} - {} - {}.{}",
        safe(project, "project"),
        safe(domain, "source"),
        if kind == "source" {
            "исходники"
        } else {
            "переводы"
        },
        if docx { "docx" } else { "zip" }
    )
}
fn validate_kind(kind: &str) -> Result<()> {
    if matches!(kind, "source" | "translation") {
        Ok(())
    } else {
        Err("unknown chapter exchange kind".into())
    }
}
fn validate_index(index: i64, seen: &mut HashSet<i64>) -> Result<()> {
    if index <= 0 || !seen.insert(index) {
        Err("Некорректная или повторяющаяся метка главы".into())
    } else {
        Ok(())
    }
}
fn chosen_rows<'a>(rows: &'a [Value], kind: &str, docx: bool) -> Result<Vec<&'a Value>> {
    validate_kind(kind)?;
    let mut selected = Vec::new();
    let mut seen = HashSet::new();
    for row in rows {
        let keys: &[&str] = if kind == "translation" {
            &["translated_text"]
        } else if docx {
            &[
                "source_text",
                "normalized_source_text",
                "edited_source_text",
            ]
        } else {
            &["source_text", "edited_source_text"]
        };
        if keys.iter().all(|k| trim(field(row, k)).is_empty()) {
            continue;
        }
        let index = num(row, "chapter_index");
        validate_index(index, &mut seen)?;
        if docx && index > 999999 {
            return Err("DOCX v1 chapter bookmark exceeds six digits".into());
        }
        selected.push(row);
    }
    if selected.is_empty() {
        return Err("Нет глав для экспорта".into());
    }
    Ok(selected)
}
fn working(row: &Value) -> (&str, bool, bool) {
    let original = field(row, "source_text");
    let normalized = field(row, "normalized_source_text");
    let edited = field(row, "edited_source_text");
    let had_edited = !trim(field(row, "edited_at")).is_empty();
    let had_normalized = !trim(normalized).is_empty();
    (
        if had_edited {
            edited
        } else if had_normalized {
            normalized
        } else {
            original
        },
        had_edited,
        had_normalized,
    )
}
fn xml_text(s: &str) -> String {
    s.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
}
fn put(z: &mut ZipWriter<File>, name: &str, data: &[u8]) -> Result<()> {
    z.start_file(
        name,
        SimpleFileOptions::default().compression_method(CompressionMethod::Deflated),
    )?;
    z.write_all(data)?;
    Ok(())
}
fn paragraph(out: &mut String, text: &str, style: &str, bookmark: Option<(&str, usize)>) {
    out.push_str(&format!(
        r#"<w:p><w:pPr><w:pStyle w:val="{style}"/></w:pPr>"#
    ));
    if let Some((name, id)) = bookmark {
        out.push_str(&format!(
            r#"<w:bookmarkStart w:id="{id}" w:name="{name}"/>"#
        ));
    }
    if !text.is_empty() {
        let space = if text.starts_with(' ') || text.ends_with(' ') || text.contains("  ") {
            r#" xml:space="preserve""#
        } else {
            ""
        };
        out.push_str(&format!("<w:r><w:t{space}>{}</w:t></w:r>", xml_text(text)));
    }
    if let Some((_, id)) = bookmark {
        out.push_str(&format!(r#"<w:bookmarkEnd w:id="{id}"/>"#));
    }
    out.push_str("</w:p>");
}
const CONTENT_TYPES: &str = r#"<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="xml" ContentType="application/xml"/>
  <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
  <Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
  <Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>
  <Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/>
</Types>"#;
const ROOT_RELS: &str = r#"<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
  <Relationship Id="rId2" Type="http://schemas.openxmlformats.org/package/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>
  <Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties" Target="docProps/app.xml"/>
</Relationships>"#;
const DOCUMENT_RELS: &str = r#"<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>"#;
const STYLES: &str = r#"<?xml version="1.0" encoding="UTF-8"?><w:styles xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:eastAsia="Microsoft YaHei"/><w:sz w:val="22"/><w:szCs w:val="22"/></w:rPr></w:rPrDefault><w:pPrDefault><w:pPr><w:spacing w:after="120" w:line="276" w:lineRule="auto"/></w:pPr></w:pPrDefault></w:docDefaults><w:style w:type="paragraph" w:styleId="Normal" w:default="1"><w:name w:val="Normal"/><w:pPr></w:pPr><w:rPr></w:rPr></w:style><w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/><w:basedOn w:val="Normal"/><w:pPr><w:jc w:val="center"/><w:spacing w:after="180"/></w:pPr><w:rPr><w:sz w:val="36"/><w:szCs w:val="36"/><w:b/></w:rPr></w:style><w:style w:type="paragraph" w:styleId="Subtitle"><w:name w:val="Subtitle"/><w:basedOn w:val="Normal"/><w:pPr><w:jc w:val="center"/><w:spacing w:after="120"/></w:pPr><w:rPr><w:sz w:val="24"/><w:szCs w:val="24"/><w:color w:val="666666"/></w:rPr></w:style><w:style w:type="paragraph" w:styleId="Meta"><w:name w:val="Meta"/><w:basedOn w:val="Normal"/><w:pPr><w:jc w:val="center"/><w:spacing w:after="60"/></w:pPr><w:rPr><w:sz w:val="18"/><w:szCs w:val="18"/><w:color w:val="777777"/></w:rPr></w:style><w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/><w:pPr><w:pageBreakBefore/><w:keepNext/><w:spacing w:after="180"/></w:pPr><w:rPr><w:sz w:val="28"/><w:szCs w:val="28"/><w:b/></w:rPr></w:style></w:styles>"#;

pub fn export_docx(
    path: &Path,
    project: &Value,
    source: &Value,
    kind: &str,
    rows: &[Value],
    created: &str,
) -> Result<Value> {
    let rows = chosen_rows(rows, kind, true)?;
    let hash = source_hash(source);
    let title = fallback(trim(field(project, "title_ru")), "Экспорт глав");
    let mut doc =
        format!(r#"<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="{W}"><w:body>"#);
    paragraph(&mut doc, title, "Title", Some(("FCA_VERSION_1", 1)));
    let label = if kind == "source" {
        "Собранные исходники"
    } else {
        "Переводы"
    };
    let kind_mark = format!("FCA_KIND_{}", kind.to_uppercase());
    paragraph(&mut doc, label, "Subtitle", Some((&kind_mark, 2)));
    let source_mark = format!("FCA_SOURCE_{hash}");
    paragraph(
        &mut doc,
        &format!(
            "Источник: {} / {}",
            fallback(trim(domain(source)), "—"),
            fallback(trim(field(source, "external_book_id")), "—")
        ),
        "Meta",
        Some((&source_mark, 3)),
    );
    paragraph(
        &mut doc,
        &format!("Глав в документе: {}", rows.len()),
        "Meta",
        None,
    );
    paragraph(&mut doc,"Документ можно редактировать в Microsoft Word или LibreOffice. Не удаляйте целиком заголовки глав: по ним приложение сохраняет привязку при реимпорте.","Meta",None);
    for (i, row) in rows.iter().enumerate() {
        let index = num(row, "chapter_index");
        let title = trim(field(row, "chapter_title"));
        let heading = if title.is_empty() {
            format!("Глава {index}")
        } else {
            format!("{index}. {title}")
        };
        paragraph(
            &mut doc,
            &heading,
            "Heading1",
            Some((&format!("FCA_CHAPTER_{index:06}"), i + 4)),
        );
        let body = if kind == "source" {
            working(row).0
        } else {
            field(row, "translated_text")
        };
        for line in lf(body).split('\n') {
            paragraph(&mut doc, line, "Normal", None);
        }
    }
    doc.push_str(r#"<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1134" w:right="1134" w:bottom="1134" w:left="1134" w:header="567" w:footer="567" w:gutter="0"/></w:sectPr></w:body></w:document>"#);
    // Validate XML before writing: an illegal control character must not corrupt a prior export.
    Document::parse(&doc)?;
    let core = format!(
        r#"<?xml version="1.0" encoding="UTF-8"?><cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:dcterms="http://purl.org/dc/terms/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"><dc:title>{}</dc:title><dc:creator>full_cycle_app</dc:creator><cp:lastModifiedBy>full_cycle_app</cp:lastModifiedBy><dcterms:created xsi:type="dcterms:W3CDTF">{}</dcterms:created></cp:coreProperties>"#,
        xml_text(fallback(field(project, "title_ru"), "Экспорт глав")),
        xml_text(created)
    );
    const APP: &str = r#"<?xml version="1.0" encoding="UTF-8"?><Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"><Application>full_cycle_app</Application></Properties>"#;
    if let Some(p) = path.parent().filter(|p| !p.as_os_str().is_empty()) {
        fs::create_dir_all(p)?;
    }
    atomic_output(path, |file| {
        let mut zip = ZipWriter::new(file);
        for (name, data) in [
            ("[Content_Types].xml", CONTENT_TYPES),
            ("_rels/.rels", ROOT_RELS),
            ("docProps/core.xml", &core),
            ("docProps/app.xml", APP),
            ("word/document.xml", &doc),
            ("word/styles.xml", STYLES),
            ("word/_rels/document.xml.rels", DOCUMENT_RELS),
        ] {
            put(&mut zip, name, data.as_bytes())?;
        }
        zip.finish()?.sync_all()?;
        Ok(())
    })?;
    Ok(
        json!({"format":DOCX_FORMAT,"version":1,"kind":kind,"chapter_count":rows.len(),"source_identity_hash":hash,"path":path.to_string_lossy()}),
    )
}
fn word(n: Node<'_, '_>, name: &str) -> bool {
    n.has_tag_name((W, name))
}
fn bookmark<'a, 'input>(n: Node<'a, 'input>) -> &'a str {
    n.attribute((W, "name")).unwrap_or("")
}
fn paragraph_text(p: Node<'_, '_>) -> String {
    let mut s = String::new();
    for n in p.descendants() {
        if word(n, "t") {
            if let Some(v) = n
                .first_child()
                .filter(|c| c.is_text())
                .and_then(|c| c.text())
            {
                s.push_str(v);
            }
        } else if word(n, "tab") {
            s.push('\t');
        } else if word(n, "br") || word(n, "cr") {
            s.push('\n');
        } else if word(n, "noBreakHyphen") {
            s.push('-');
        }
    }
    s
}
fn finish(chapters: &mut Vec<Value>, current: &mut Option<(i64, String, Vec<String>)>) {
    if let Some((i, title, mut paragraphs)) = current.take() {
        while paragraphs.last().is_some_and(|s| s.is_empty()) {
            paragraphs.pop();
        }
        chapters
            .push(json!({"chapter_index":i,"chapter_title":title,"text":paragraphs.join("\n")}));
    }
}
pub fn parse_docx(path: &Path) -> Result<Value> {
    let mut zip = ZipArchive::new(File::open(path)?)?;
    let xml = xml_string(&read_member(&mut zip, "word/document.xml")?)?;
    let doc = Document::parse(&xml)?;
    let mut version = 0;
    let mut kind = "";
    let mut source_hash = String::new();
    for n in doc.descendants().filter(|n| word(*n, "bookmarkStart")) {
        let name = trim(bookmark(n));
        if name.starts_with("FCA_VERSION_") {
            version = name
                .rsplit('_')
                .next()
                .unwrap_or("")
                .parse::<i64>()
                .unwrap_or(0);
        } else if name == "FCA_KIND_SOURCE" {
            kind = "source";
        } else if name == "FCA_KIND_TRANSLATION" {
            kind = "translation";
        } else if let Some(value) = name.strip_prefix("FCA_SOURCE_") {
            source_hash = trim(value).to_lowercase();
        }
    }
    if version != 1 {
        return Err("Неподдерживаемая версия DOCX-обмена".into());
    }
    validate_kind(kind)?;
    let body = doc
        .root_element()
        .children()
        .find(|n| word(*n, "body"))
        .ok_or("В DOCX отсутствует тело документа")?;
    let mut chapters = Vec::new();
    let mut current = None;
    for p in body.children().filter(|n| word(*n, "p")) {
        let index = p
            .descendants()
            .filter(|n| word(*n, "bookmarkStart"))
            .filter_map(|n| bookmark(n).strip_prefix("FCA_CHAPTER_"))
            .find(|s| s.len() == 6 && s.bytes().all(|b| b.is_ascii_digit()))
            .and_then(|s| s.parse::<i64>().ok())
            .unwrap_or(0);
        let text = paragraph_text(p);
        if index > 0 {
            finish(&mut chapters, &mut current);
            let title = trim(&text);
            let title = title
                .strip_prefix(&format!("{index}."))
                .map(trim)
                .unwrap_or(title);
            let title = if title == format!("Глава {index}") {
                ""
            } else {
                title
            };
            current = Some((index, title.to_owned(), Vec::new()));
        } else if let Some((_, _, paragraphs)) = &mut current {
            paragraphs.push(text);
        }
    }
    finish(&mut chapters, &mut current);
    let mut seen = HashSet::new();
    for c in &chapters {
        validate_index(num(c, "chapter_index"), &mut seen)?;
        if trim(field(c, "text")).is_empty() {
            return Err("Глава в DOCX пуста".into());
        }
    }
    if chapters.is_empty() {
        return Err("В DOCX не найдено ни одной главы с метками full_cycle_app".into());
    }
    Ok(
        json!({"format":DOCX_FORMAT,"version":version,"kind":kind,"chapter_count":chapters.len(),"source_identity_hash":source_hash,"chapters":chapters}),
    )
}
pub fn inspect_docx(path: &Path) -> Result<Value> {
    let mut doc = parse_docx(path)?;
    for item in doc["chapters"].as_array_mut().unwrap() {
        item.as_object_mut().unwrap().remove("text");
    }
    Ok(doc)
}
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
fn plan(kind: &str, same: bool, rows: Vec<Value>) -> Value {
    let indexes = rows
        .iter()
        .map(|r| num(r, "chapter_index"))
        .collect::<Vec<_>>();
    json!({"kind":kind,"same_source":same,"chapter_count":rows.len(),"chapter_indexes":indexes,"payload":rows})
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
pub fn plan_docx(path: &Path, source: &Value, current: &[Value], edited_at: &str) -> Result<Value> {
    let doc = parse_docx(path)?;
    let kind = field(&doc, "kind");
    let same = document_matches(&doc, source);
    let lookup: HashMap<i64, &Value> = current
        .iter()
        .map(|x| (num(x, "chapter_index"), x))
        .collect();
    let mut rows = Vec::new();
    let empty = Value::Null;
    for item in doc["chapters"].as_array().unwrap() {
        let i = num(item, "chapter_index");
        let imported = field(item, "text");
        let row = lookup.get(&i).copied().unwrap_or(&empty);
        let mut base = json!({"chapter_index":i,"chapter_title":fallback(field(row,"chapter_title"),field(item,"chapter_title")),"chapter_url":field(row,"chapter_url")});
        let fields = if kind == "source" {
            let original = field(row, "source_text");
            let normalized = field(row, "normalized_source_text");
            if trim(original).is_empty() {
                return Err(
                    "DOCX-реимпорт исходников требует существующий parser-original в БД".into(),
                );
            }
            let existing = if !trim(field(row, "edited_at")).is_empty() {
                field(row, "edited_source_text")
            } else {
                ""
            };
            let baseline = fallback(existing, fallback(normalized, original));
            let edited = if !existing.is_empty() && imported == existing {
                existing
            } else if imported == baseline {
                ""
            } else {
                imported
            };
            json!({"source_text":original,"normalized_source_text":normalized,"edited_source_text":edited,"normalization_status":field(row,"normalization_status"),"normalization_meta_json":fallback(field(row,"normalization_meta_json"),"{}"),"normalized_at":field(row,"normalized_at")})
        } else {
            let old = field(row, "translated_text");
            let unchanged = !old.is_empty() && old == imported;
            let old_html = field(row, "translated_html");
            let html = if unchanged && !old_html.is_empty() {
                old_html.to_owned()
            } else {
                text_to_html(imported)
            };
            let status = if unchanged {
                fallback(field(row, "translation_status"), "translated")
            } else {
                "edited"
            };
            json!({"translated_text":imported,"translated_html":html,"translation_status":status,"translation_source_hash":if unchanged&&same{field(row,"translation_source_hash")}else{""},"translation_edited_at":if !unchanged{edited_at}else if status=="edited"{field(row,"translation_edited_at")}else{""}})
        };
        base.as_object_mut()
            .unwrap()
            .extend(fields.as_object().unwrap().clone());
        rows.push(base);
    }
    Ok(plan(kind, same, rows))
}
