//! Frozen original batch_instruction and PromptBuilder's HTML-mode
//! dynamic examples, user template and mandatory TSEG/QA contracts.
use crate::{
    book_text::Result,
    html_dom::{name, Fragment},
    translation_prompt::safe_format,
};
use regex::Regex;
use serde_json::Value;
use std::sync::OnceLock;

fn config() -> &'static Value {
    static CONFIG: OnceLock<Value> = OnceLock::new();
    CONFIG.get_or_init(|| {
        serde_json::from_str(include_str!(
            "../../../../../src/full_cycle_app/resources/translation/internal_prompts.json"
        ))
        .expect("immutable original internal_prompts.json")
    })
}

fn template(v: &Value) -> String {
    v.as_array().map_or_else(
        || v.as_str().unwrap_or("").to_owned(),
        |rows| {
            rows.iter()
                .map(|row| row.as_str().unwrap_or(""))
                .collect::<Vec<_>>()
                .join("\n")
        },
    )
}

fn language(html: &str) -> &'static str {
    let f = Fragment::new(html);
    let text = f.get_text(0);
    let mut counts = [0usize; 4];
    for c in text.chars().take(4000) {
        let index = match c {
            '\u{4e00}'..='\u{9fff}' => Some(0),
            '\u{ac00}'..='\u{d7af}' => Some(1),
            '\u{3040}'..='\u{309f}' | '\u{30a0}'..='\u{30ff}' => Some(2),
            'a'..='z' | 'A'..='Z' => Some(3),
            _ => None,
        };
        if let Some(i) = index {
            counts[i] += 1;
        }
    }
    let best = counts
        .iter()
        .enumerate()
        .max_by_key(|(i, count)| (**count, std::cmp::Reverse(*i)))
        .map(|(i, count)| (i, *count));
    match best {
        Some((i, count)) if count > 0 => ["zh", "ko", "jp", "en"][i],
        _ => "en",
    }
}

fn blocks(html: &str) -> Vec<String> {
    let f = Fragment::new(html);
    f.order(0)
        .iter()
        .map(|id| name(&f.nodes[*id].kind))
        .filter(|n| {
            matches!(
                *n,
                "p" | "div" | "h1" | "h2" | "h3" | "h4" | "h5" | "h6" | "li" | "blockquote"
            )
        })
        .map(str::to_owned)
        .collect()
}

fn preserves(example: &str) -> bool {
    static RE: OnceLock<Regex> = OnceLock::new();
    let re = RE
        .get_or_init(|| Regex::new(r"(?s)Src:\s*(.*?)\nTgt:\s*(.*?)(?:\n\*\(Context:|$)").unwrap());
    re.captures(example)
        .is_none_or(|m| blocks(&m[1]) == blocks(&m[2]))
}

fn examples(text: &str, tseg: bool) -> String {
    let db = &config()["translation_output_examples"];
    let rows = db
        .get(language(text))
        .or_else(|| db.get("en"))
        .or_else(|| db.get("base"));
    let Some(rows) = rows else {
        return String::new();
    };
    if let Some(rows) = rows.as_array() {
        rows.iter()
            .filter_map(Value::as_str)
            .filter(|s| !tseg || preserves(s))
            .collect::<Vec<_>>()
            .join("\n")
    } else {
        rows.as_str().unwrap_or("").to_owned()
    }
}

const QA: &str = "\n\n### DETERMINISTIC QA CONTRACT\nThe final Russian visible text must not contain untranslated Chinese/Japanese/Korean characters. Translate dates and quantities naturally in Russian; their numeric notation does not need to mirror the source literally.";
const TSEG: &str = concat!(
    "\n\n### КОНТРАКТ ПОЛНОТЫ\n",
    "Сохрани каждый комментарий <!-- TSEG_XXXXXX --> ТОЧНО ОДИН РАЗ, в исходном порядке. ",
    "Сразу после каждого TSEG сохрани связанный комментарий <!-- TSRC_XXXXXXXXXXXX --> без изменения hash. ",
    "Не удаляй, не дублируй, не переименовывай и не разлучай эти пары маркеров. ",
    "Каждый TSEG/TSRC envelope — жесткая граница source unit: можно литературно перестраивать текст только внутри одного envelope, ",
    "но нельзя переносить текст между соседними TSEG, объединять, разделять или переставлять их содержимое. ",
    "Этот TSEG-контракт ИМЕЕТ ПРИОРИТЕТ над любыми общими инструкциями выше о свободе <p>, объединении, разделении или перестановке абзацев."
);

/// Return original user prompt; system instruction selection and filtered
/// chapter-scoped glossary are provided by the caller, as in Python.
pub fn build_prompt(combined: &str, custom: &str, glossary: &str) -> Result<String> {
    let tpl = template(&config()["batch_instruction"]);
    if tpl.is_empty() {
        return Err("missing original batch instruction".into());
    }
    let text = safe_format(&tpl, &[("full_text_for_api".into(), combined.into())]);
    Ok(format_html_prompt(&text, custom, glossary))
}

/// Direct text translation uses the same standard HTML prompt without
/// the batch protocol or chapter markers.
pub fn build_raw_prompt(source: &str, custom: &str, glossary: &str) -> String {
    format_html_prompt(&format!("\n```html\n{source}\n```\n"), custom, glossary)
}

fn format_html_prompt(text: &str, custom: &str, glossary: &str) -> String {
    let tseg = text.contains("<!-- TSEG_");
    let glossary = if glossary.contains("Глоссарий пуст") {
        ""
    } else {
        glossary
    };
    let mut prompt = safe_format(
        custom,
        &[
            ("text".into(), text.to_owned()),
            ("glossary".into(), glossary.into()),
            ("format_examples".into(), examples(text, tseg)),
        ],
    );
    if tseg {
        static REMOVE: OnceLock<Regex> = OnceLock::new();
        let re = REMOVE
            .get_or_init(|| Regex::new(r"(?mi)^.*\*\*Свобода тега `<p>`:\*\*.*(?:\n|$)").unwrap());
        prompt = re.replace_all(&prompt, "").into_owned();
    }
    prompt.push_str(QA);
    if tseg {
        prompt.push_str(TSEG);
    }
    prompt
}
