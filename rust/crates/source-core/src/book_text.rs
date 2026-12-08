//! N21 document conversion. No UI, external commands, or writes to project databases.
//! XML and HTML tokenization use locked libraries. HTML token extraction is not a DOM serializer.
use html5gum::{DefaultEmitter, Token, Tokenizer};
use regex::Regex;
use roxmltree::{Document, Node};
use std::{
    fs,
    io::{Cursor, Read, Seek},
    path::Path,
    sync::OnceLock,
};
use zip::ZipArchive;

pub type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;
const WORD: &str = "http://schemas.openxmlformats.org/wordprocessingml/2006/main";
pub(crate) const MAX_MEMBER: u64 = 128 * 1024 * 1024;
pub(crate) fn py_space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}
pub(crate) fn trim(s: &str) -> &str {
    s.trim_matches(py_space)
}
pub(crate) fn lf(s: &str) -> String {
    s.replace("\r\n", "\n").replace('\r', "\n")
}
pub(crate) fn collapse(s: &str) -> String {
    static RE: OnceLock<Regex> = OnceLock::new();
    let value = lf(s).replace('\u{a0}', " ");
    trim(
        &RE.get_or_init(|| Regex::new(r"\n[ \t]*\n(?:[ \t]*\n)+").unwrap())
            .replace_all(&value, "\n\n"),
    )
    .to_owned()
}
pub(crate) fn decode_ignore(mut bytes: &[u8]) -> String {
    let mut out = String::new();
    loop {
        match std::str::from_utf8(bytes) {
            Ok(rest) => {
                out.push_str(rest);
                return out;
            }
            Err(err) => {
                let (prefix, rest) = bytes.split_at(err.valid_up_to());
                out.push_str(std::str::from_utf8(prefix).expect("valid prefix"));
                if let Some(len) = err.error_len() {
                    bytes = &rest[len..];
                } else {
                    return out;
                }
            }
        }
    }
}
pub(crate) fn xml_string(bytes: &[u8]) -> Result<String> {
    if bytes.starts_with(&[0xff, 0xfe]) || bytes.starts_with(&[0xfe, 0xff]) {
        if bytes.len() % 2 != 0 {
            return Err("invalid UTF-16 XML".into());
        }
        let little = bytes[0] == 0xff;
        let words: Vec<u16> = bytes[2..]
            .chunks_exact(2)
            .map(|p| {
                if little {
                    u16::from_le_bytes([p[0], p[1]])
                } else {
                    u16::from_be_bytes([p[0], p[1]])
                }
            })
            .collect();
        return Ok(String::from_utf16(&words)?);
    }
    Ok(std::str::from_utf8(bytes)?
        .trim_start_matches('\u{feff}')
        .to_owned())
}
pub(crate) fn read_member<R: Read + Seek>(zip: &mut ZipArchive<R>, name: &str) -> Result<Vec<u8>> {
    let mut member = zip.by_name(name)?;
    if member.size() > MAX_MEMBER {
        return Err(format!("archive member too large: {name}").into());
    }
    let mut bytes = Vec::new();
    (&mut member).take(MAX_MEMBER + 1).read_to_end(&mut bytes)?;
    if bytes.len() as u64 > MAX_MEMBER {
        return Err("archive member too large".into());
    }
    Ok(bytes)
}
pub fn normalize_n21_full_translation_text(text: &str) -> (String, bool) {
    static OUTER: OnceLock<Regex> = OnceLock::new();
    static INNER: OnceLock<Regex> = OnceLock::new();
    static SEPARATOR: OnceLock<Regex> = OnceLock::new();
    static BLANK: OnceLock<Regex> = OnceLock::new();
    let text = lf(&text.replace(
        ['\u{feff}', '\u{200b}', '\u{200c}', '\u{200d}', '\u{2060}'],
        "",
    ));
    let outer = OUTER.get_or_init(|| Regex::new(r"(?i)^\s*ГЛАВА\s+\d+\s*:\s*(.+?)\s*$").unwrap());
    let inner = INNER.get_or_init(|| {
        Regex::new(r"(?i)^\s*(?:#{1,6}\s*)?(глава|chapter|episode|часть|том|第)\b").unwrap()
    });
    let separator = SEPARATOR.get_or_init(|| Regex::new(r"^\s*={10,}\s*$").unwrap());
    let mut changed = false;
    let mut lines = Vec::new();
    for line in text.split('\n') {
        if separator.is_match(line) {
            changed = true;
            continue;
        }
        if let Some(m) = outer.captures(line) {
            let tail = trim(m.get(1).unwrap().as_str());
            if !tail.is_empty() && inner.is_match(tail) {
                lines.push(tail);
                changed = true;
                continue;
            }
        }
        lines.push(line);
    }
    if !changed {
        return (trim(&text).to_owned(), false);
    }
    let normalized = lines.join("\n");
    (
        trim(
            &BLANK
                .get_or_init(|| Regex::new(r"\n{4,}").unwrap())
                .replace_all(&normalized, "\n\n\n"),
        )
        .to_owned(),
        true,
    )
}
fn word(n: Node<'_, '_>, name: &str) -> bool {
    n.has_tag_name((WORD, name))
}
fn word_text(n: Node<'_, '_>) -> String {
    let s = n
        .descendants()
        .filter(|x| word(*x, "t"))
        .filter_map(|x| {
            x.first_child()
                .filter(|y| y.is_text())
                .and_then(|y| y.text())
        })
        .collect::<String>();
    trim(&s).to_owned()
}
pub fn docx_bytes_to_text_fast(bytes: &[u8], keep_empty: bool, textboxes: bool) -> Result<String> {
    let mut zip = ZipArchive::new(Cursor::new(bytes))?;
    let xml = xml_string(&read_member(&mut zip, "word/document.xml")?)?;
    let doc = Document::parse(&xml)?;
    let Some(body) = doc.root_element().children().find(|n| word(*n, "body")) else {
        return Ok(String::new());
    };
    let mut lines = Vec::new();
    for child in body.children() {
        if word(child, "p") {
            let value = word_text(child);
            if keep_empty || !value.is_empty() {
                lines.push(value);
            }
        } else if word(child, "tbl") {
            for row in child.descendants().filter(|n| word(*n, "tr")) {
                let mut cells = Vec::new();
                for cell in row.descendants().filter(|n| word(*n, "tc")) {
                    let ps = cell
                        .descendants()
                        .filter(|n| word(*n, "p"))
                        .map(word_text)
                        .filter(|s| keep_empty || !s.is_empty())
                        .collect::<Vec<_>>()
                        .join("\n");
                    cells.push(trim(&ps).to_owned());
                }
                let line = cells.join("\t").trim_end_matches(py_space).to_owned();
                if keep_empty || !line.is_empty() {
                    lines.push(line);
                }
            }
        }
    }
    if textboxes {
        let values: Vec<String> = doc
            .descendants()
            .filter(|n| word(*n, "txbxContent"))
            .flat_map(|n| n.descendants().filter(|x| word(*x, "p")))
            .map(word_text)
            .filter(|s| keep_empty || !s.is_empty())
            .collect();
        if !values.is_empty() {
            lines.extend([String::new(), "[[TEXTBOXES]]".to_owned()]);
            lines.extend(values);
        }
    }
    Ok(trim(&lines.join("\n")).to_owned())
}
pub fn zip_docx_to_text(
    path: &Path,
    selected: Option<&str>,
    textboxes: bool,
) -> Result<(String, String)> {
    let mut zip = ZipArchive::new(fs::File::open(path)?)?;
    let mut candidates = zip
        .file_names()
        .filter(|name| {
            name.to_lowercase().ends_with(".docx")
                && !name.starts_with("__MACOSX/")
                && !name.rsplit('/').next().unwrap_or("").starts_with("._")
        })
        .map(str::to_owned)
        .collect::<Vec<_>>();
    candidates.sort();
    let first = candidates.first().ok_or("В ZIP не найден .docx")?;
    let target = selected
        .filter(|x| !x.is_empty())
        .unwrap_or(first)
        .to_owned();
    let bytes = read_member(&mut zip, &target)?;
    Ok((docx_bytes_to_text_fast(&bytes, false, textboxes)?, target))
}
#[derive(Clone, Debug)]
struct TextPart {
    text: String,
    body: bool,
    heading: Option<usize>,
    title: bool,
}
#[derive(Clone, Debug)]
struct Frame {
    name: String,
    heading: Option<usize>,
}
#[derive(Default)]
struct HtmlText {
    parts: Vec<TextPart>,
    headings: Vec<bool>,
    has_body: bool,
}
fn parse_html(raw: &str, drop_tags: &[&str]) -> HtmlText {
    let mut emitter = DefaultEmitter::default();
    emitter.naively_switch_states(true);
    let mut stack: Vec<Frame> = Vec::new();
    let mut out = HtmlText::default();
    for token in Tokenizer::new_with_emitter(raw, emitter).flatten() {
        match token {
            Token::StartTag(tag) => {
                let name = String::from_utf8_lossy(&tag.name).into_owned();
                let dropped = stack.iter().any(|f| drop_tags.contains(&f.name.as_str()))
                    || drop_tags.contains(&name.as_str());
                let body = stack.iter().any(|f| f.name == "body");
                if name == "body" && !dropped {
                    out.has_body = true;
                }
                let heading = if !dropped && matches!(name.as_str(), "h1" | "h2" | "h3") {
                    let id = out.headings.len();
                    out.headings.push(body);
                    Some(id)
                } else {
                    None
                };
                if !tag.self_closing
                    && !matches!(
                        name.as_str(),
                        "area"
                            | "base"
                            | "br"
                            | "col"
                            | "embed"
                            | "hr"
                            | "img"
                            | "input"
                            | "link"
                            | "meta"
                            | "param"
                            | "source"
                            | "track"
                            | "wbr"
                    )
                {
                    stack.push(Frame { name, heading });
                }
            }
            Token::EndTag(tag) => {
                let name = String::from_utf8_lossy(&tag.name);
                if let Some(i) = stack.iter().rposition(|f| f.name == name.as_ref()) {
                    stack.truncate(i);
                }
            }
            Token::String(s) => {
                if stack.iter().any(|f| drop_tags.contains(&f.name.as_str())) {
                    continue;
                }
                let mut text = String::from_utf8_lossy(&s).into_owned();
                // html.parser compresses whitespace-only text nodes outside pre/textarea.
                if !text.is_empty()
                    && text
                        .chars()
                        .all(|c| matches!(c, ' ' | '\t' | '\n' | '\r' | '\u{c}'))
                    && !stack
                        .iter()
                        .any(|f| matches!(f.name.as_str(), "pre" | "textarea"))
                {
                    text = if text.contains('\n') {
                        "\n".into()
                    } else {
                        " ".into()
                    };
                }
                out.parts.push(TextPart {
                    text,
                    body: stack.iter().any(|f| f.name == "body"),
                    heading: stack.iter().find_map(|f| f.heading),
                    title: stack.iter().any(|f| f.name == "title"),
                });
            }
            _ => {}
        }
    }
    out
}
fn service_tags() -> &'static [&'static str] {
    &["script", "style", "noscript", "template"]
}
pub fn html_to_text(raw: &str) -> String {
    let html = parse_html(raw, service_tags());
    collapse(
        &html
            .parts
            .into_iter()
            .map(|p| p.text)
            .collect::<Vec<_>>()
            .join("\n"),
    )
}
fn joined_trimmed<'a>(parts: impl Iterator<Item = &'a TextPart>, sep: &str) -> String {
    parts
        .map(|p| trim(&p.text))
        .filter(|p| !p.is_empty())
        .collect::<Vec<_>>()
        .join(sep)
}
pub fn epub_title_body(raw: &str, fallback: &str) -> (String, String) {
    let original = parse_html(raw, &[]);
    let heading = original
        .headings
        .iter()
        .position(|b| !original.has_body || *b);
    let mut title = joined_trimmed(
        original
            .parts
            .iter()
            .filter(|p| heading.is_some() && p.heading == heading),
        " ",
    );
    if title.is_empty() {
        title = joined_trimmed(original.parts.iter().filter(|p| p.title), " ");
    }
    if title.is_empty() {
        title = fallback.to_owned();
    }
    let html = parse_html(raw, service_tags());
    let heading = html.headings.iter().position(|b| !html.has_body || *b);
    let heading_text = joined_trimmed(
        html.parts
            .iter()
            .filter(|p| heading.is_some() && p.heading == heading),
        " ",
    );
    let remove = heading.is_some() && !heading_text.is_empty() && heading_text == title;
    let body = joined_trimmed(
        html.parts
            .iter()
            .filter(|p| (!html.has_body || p.body) && (!remove || p.heading != heading)),
        "\n",
    );
    (title, collapse(&body))
}
pub fn fb2_to_text(raw: &str) -> String {
    match Document::parse(raw.trim_start_matches('\u{feff}')) {
        Ok(doc) => {
            let root = doc.root_element();
            let body = root
                .descendants()
                .find(|n| n.is_element() && n.tag_name().name().eq_ignore_ascii_case("body"))
                .unwrap_or(root);
            let lines = body
                .descendants()
                .filter(|n| {
                    n.is_element()
                        && matches!(
                            n.tag_name().name().to_ascii_lowercase().as_str(),
                            "p" | "subtitle" | "text-author" | "v"
                        )
                })
                .map(|n| {
                    let text = n
                        .descendants()
                        .filter(|n| n.is_text())
                        .filter_map(|n| n.text())
                        .collect::<String>()
                        .replace('\u{a0}', " ");
                    trim(&text).to_owned()
                })
                .filter(|s| !s.is_empty())
                .collect::<Vec<_>>();
            collapse(&lines.join("\n"))
        }
        Err(_) => {
            let html = parse_html(
                raw,
                &["binary", "stylesheet", "script", "style", "template"],
            );
            collapse(
                &html
                    .parts
                    .into_iter()
                    .filter(|p| !html.has_body || p.body)
                    .map(|p| p.text)
                    .collect::<Vec<_>>()
                    .join("\n"),
            )
        }
    }
}
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ConvertedDocument {
    pub text: String,
    pub source_format: &'static str,
    pub embedded_name: String,
}
pub fn convert_document(path: &Path) -> Result<ConvertedDocument> {
    let suffix = path
        .extension()
        .and_then(|s| s.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    let (text, source_format, embedded_name) = match suffix.as_str() {
        "txt" | "text" => (
            String::from_utf8_lossy(&fs::read(path)?).into_owned(),
            "TXT",
            String::new(),
        ),
        "docx" => (
            docx_bytes_to_text_fast(&fs::read(path)?, false, false)?,
            "DOCX",
            String::new(),
        ),
        "zip" => {
            let (t, n) = zip_docx_to_text(path, None, false)?;
            (t, "ZIP/DOCX", n)
        }
        "html" | "htm" => (
            html_to_text(&decode_ignore(&fs::read(path)?)),
            "HTML",
            String::new(),
        ),
        "fb2" => (
            fb2_to_text(&decode_ignore(&fs::read(path)?)),
            "FB2",
            String::new(),
        ),
        "pdf" => return Err("PDF пока не поддержан".into()),
        _ => return Err(format!("Неподдерживаемый формат файла: {suffix}").into()),
    };
    let (text, _) = normalize_n21_full_translation_text(&text);
    if text.is_empty() {
        return Err("После конвертации текст пуст".into());
    }
    Ok(ConvertedDocument {
        text,
        source_format,
        embedded_name,
    })
}
