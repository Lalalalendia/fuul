//! DOCX v1 codec: original immutable bookmarks and source fingerprint.
use crate::{
    book_text::{lf, read_member, trim, xml_string, Result},
    exchange_common::{
        chosen_rows, domain, fallback, field, num, put, source_hash, validate_index, validate_kind,
        working, DOCX_FORMAT,
    },
    file_identity::atomic_output,
};
use roxmltree::{Document, Node};
use serde_json::{json, Value};
use std::{
    collections::HashSet,
    fs::{self, File},
    path::Path,
};
use zip::{ZipArchive, ZipWriter};

const W: &str = "http://schemas.openxmlformats.org/wordprocessingml/2006/main";
fn xml_text(s: &str) -> String {
    s.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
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
fn read_docx_identity(doc: &Document<'_>) -> Result<(i64, &'static str, String)> {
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
    Ok((version, kind, source_hash))
}

pub fn parse_docx(path: &Path) -> Result<Value> {
    let mut zip = ZipArchive::new(File::open(path)?)?;
    let xml = xml_string(&read_member(&mut zip, "word/document.xml")?)?;
    let doc = Document::parse(&xml)?;
    let (version, kind, source_hash) = read_docx_identity(&doc)?;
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
