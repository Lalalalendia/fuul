//! Original glossary prompt templates embedded at compile time, unchanged.
//! Pure request preparation; caller supplies the filtered glossary and scope.
use crate::{
    book_text::{trim, Result},
    glossary_discovery as g, translation_atoms,
    translation_unicode::casefold,
};
use regex::Regex;
use serde_json::{json, Value};
use std::sync::OnceLock;
fn field<'a>(v: &'a Value, k: &str) -> &'a str {
    v[k].as_str().unwrap_or("")
}
fn list(v: &Value) -> &[Value] {
    v.as_array().map(Vec::as_slice).unwrap_or(&[])
}
fn prompts() -> &'static Value {
    static CONFIG: OnceLock<Value> = OnceLock::new();
    CONFIG.get_or_init(|| {
        serde_json::from_str(include_str!(
            "../../../../src/full_cycle_app/resources/translation/internal_prompts.json"
        ))
        .expect("immutable original internal_prompts.json")
    })
}
fn template(v: &Value) -> String {
    if let Some(list) = v.as_array() {
        list.iter()
            .map(|s| s.as_str().unwrap_or(""))
            .collect::<Vec<_>>()
            .join("\n")
    } else {
        v.as_str().unwrap_or("").to_owned()
    }
}
fn value(v: &Value) -> String {
    match v {
        Value::Null => String::new(),
        Value::String(s) => s.clone(),
        Value::Bool(b) => {
            if *b {
                "True".into()
            } else {
                "False".into()
            }
        }
        Value::Number(n) => n.to_string(),
        _ => v.to_string(),
    }
}
pub(crate) fn internal_template(name: &str) -> String {
    template(&prompts()[name])
}

pub fn safe_format(template: &str, args: &[(String, String)]) -> String {
    if template.is_empty() {
        return String::new();
    }
    let mut result = template.to_owned();
    for (k, v) in args {
        let placeholder = format!("{{{k}}}");
        let suppress = format!("<suppress_{k}_injection/>");
        if result.contains(&suppress) {
            result = result.replace(&suppress, "");
            continue;
        }
        if result.contains(&placeholder) {
            result = result.replace(&placeholder, v);
        } else if !v.is_empty() {
            if !result.ends_with('\n') {
                result.push('\n');
            }
            result.push_str(&format!("\n<{k}>\n{v}\n</{k}>\n"));
        }
    }
    result
}
pub fn safe_format_values(template: &str, args: &[(String, Value)]) -> String {
    safe_format(
        template,
        &args
            .iter()
            .map(|(k, v)| (k.clone(), value(v)))
            .collect::<Vec<_>>(),
    )
}
pub fn stale_prompt_warnings(
    custom_prompt: &str,
    text: &str,
    glossary: &str,
    preflight_status: &str,
) -> Vec<String> {
    if matches!(
        preflight_status,
        "COMPLETED" | "NOT_APPLICABLE" | "UNAVAILABLE"
    ) {
        return Vec::new();
    }
    static ANCHORS: OnceLock<Regex> = OnceLock::new();
    let re = ANCHORS.get_or_init(|| {
        Regex::new(r"[\u{3400}-\u{4dbf}\u{4e00}-\u{9fff}\u{f900}-\u{faff}]{2,16}").unwrap()
    });
    let context = format!("{text}\n{glossary}");
    let anchors = re
        .find_iter(custom_prompt)
        .map(|m| m.as_str())
        .filter(|s| !context.contains(s))
        .collect::<std::collections::BTreeSet<_>>();
    if anchors.is_empty() {
        Vec::new()
    } else {
        vec![format!("[PROMPT-CONTEXT-WARN] Custom prompt содержит CJK anchors, которых нет в текущем source/glossary: {}. Prompt сохранен без автоматической замены.",anchors.into_iter().take(6).collect::<Vec<_>>().join(", "))]
    }
}
fn merge_context(settings: &Value, db: &[Value]) -> (Vec<Value>, Value) {
    let mode = settings
        .get("glossary_merge_mode")
        .and_then(Value::as_str)
        .unwrap_or("supplement");
    let initial = settings
        .get("reference_glossary_list")
        .unwrap_or(&settings["initial_glossary_list"]);
    let glossary = if list(initial).is_empty() {
        db.to_vec()
    } else {
        g::merge(list(initial), db, mode)
    };
    let mut log = json!({});
    if !db.is_empty() {
        log["total_in_db"] = json!(db.len());
    }
    (glossary, log)
}
fn sys(settings: &Value, enabled: bool) -> Value {
    if enabled {
        settings["system_instruction"].clone()
    } else {
        Value::Null
    }
}
/// Source document JSON is supplied in compact original insertion order.
pub fn discovery_prompt(
    documents_json: &str,
    settings: &Value,
    db: &[Value],
    use_system: bool,
) -> Result<Value> {
    let documents: Value = serde_json::from_str(documents_json)?;
    let docs = documents
        .as_array()
        .ok_or("source documents must be an array")?;
    if docs
        .iter()
        .any(|d| !d.is_object() || !d["text"].is_string())
    {
        return Err("invalid source document".into());
    }
    let (glossary, mut log) = merge_context(settings, db);
    let mode = settings
        .get("glossary_merge_mode")
        .and_then(Value::as_str)
        .unwrap_or("supplement");
    let tpl = template(&prompts()["glossary_discovery_prompt"]);
    if trim(&tpl).is_empty() {
        return Err("В internal_prompts.json отсутствует glossary_discovery_prompt.".into());
    }
    let non = g::known_non_terms(list(&settings["effective_non_terms"]), docs);
    let known = if mode == "supplement" {
        g::known_terms(&glossary, docs)
    } else {
        Vec::new()
    };
    log["known_non_terms"] = json!(non.len());
    log["known_terms"] = json!(known.len());
    let args = [
        ("source_documents".into(), documents_json.into()),
        ("merge_mode".into(), mode.into()),
        ("known_non_terms".into(), serde_json::to_string(&non)?),
        ("known_terms".into(), serde_json::to_string(&known)?),
    ];
    Ok(json!([
        safe_format(&tpl, &args),
        sys(settings, use_system),
        "Промпт evidence-backed glossary discovery.",
        log,
        glossary
    ]))
}
/// Compose the legacy/canonization request from already filtered glossary data.
pub fn generation_prompt(
    combined: &str,
    settings: &Value,
    db: &[Value],
    default_prompt: &str,
    formatted: &str,
    filtered_count: usize,
    use_system: bool,
) -> Result<Value> {
    let (glossary, mut log) = merge_context(settings, db);
    let tpl = settings
        .get("glossary_generation_prompt")
        .and_then(Value::as_str)
        .unwrap_or(default_prompt);
    let include_notes = settings
        .get("send_notes_in_sequence")
        .and_then(Value::as_bool)
        .unwrap_or(true);
    let supplement = settings
        .get("glossary_merge_mode")
        .and_then(Value::as_str)
        .unwrap_or("supplement")
        == "supplement";
    let canon = field(settings, "glossary_runtime_mode") == "canonization";
    let fence = "\x60\x60\x60";
    let mut context = String::new();
    if !glossary.is_empty() && !combined.is_empty() {
        log["used_for_context"] = json!(filtered_count);
        if !formatted.is_empty() {
            context = if include_notes {
                format!("{fence}json\n{formatted}\n{fence}")
            } else {
                formatted.into()
            };
        }
    }
    let config = prompts();
    let mode = template(
        &config[if canon {
            "glossary_context_canonization"
        } else if include_notes && !supplement {
            "glossary_context_full_update_mode"
        } else {
            "glossary_context_simple"
        }],
    );
    let examples = &config["glossary_output_examples"];
    let mut chosen = list(&examples["base"]).to_vec();
    let sample = combined.chars().take(5000).collect::<String>();
    let zh = sample
        .chars()
        .any(|c| ('\u{4e00}'..='\u{9fff}').contains(&c));
    let ko = sample
        .chars()
        .any(|c| ('\u{ac00}'..='\u{d7af}').contains(&c));
    let jp = sample
        .chars()
        .any(|c| ('\u{3040}'..='\u{309f}').contains(&c) || ('\u{30a0}'..='\u{30ff}').contains(&c));
    for (yes, key) in [
        (zh, "zh"),
        (ko, "ko"),
        (jp, "jp"),
        (!zh && !ko && !jp, "en"),
    ] {
        if yes {
            chosen.extend_from_slice(list(&examples[key]));
        }
    }
    let examples_content = format!(
        "{fence}json\n{{\n{}\n}}\n{fence}",
        chosen
            .iter()
            .map(|v| v.as_str().unwrap_or(""))
            .collect::<Vec<_>>()
            .join(",\n")
    );
    let args = [
        ("mode".into(), mode),
        ("glossary".into(), context),
        ("text".into(), combined.into()),
        ("examples".into(), examples_content),
    ];
    let report = if canon {
        "Промпт canonization после evidence-backed discovery."
    } else {
        "Промпт для пакетной генерации (Smart Examples v1)."
    };
    Ok(json!([
        safe_format(tpl, &args),
        sys(settings, use_system),
        report,
        log,
        glossary
    ]))
}

/// Original literary-only filter; custom formatting directives cannot
/// replace the machine-owned coverage/DOM contract.
pub fn unit_style(custom: &str) -> String {
    const BANNED: &[&str] = &[
        "html",
        "dom",
        "tag",
        "tseg",
        "tsrc",
        "json",
        "output contract",
        "source fragment",
        "formatting_examples",
        "dash_logic_example",
        "trigger operator",
        "u+2500",
        "unit_id",
        "source_units",
        "source_atoms",
        "```",
        "<glossary>",
        "</glossary>",
        "{glossary}",
    ];
    const HEADINGS: &[&str] = &[
        "style",
        "стил",
        "objective",
        "цель",
        "content",
        "содерж",
        "literary",
        "литератур",
    ];
    static PLACEHOLDER: OnceLock<Regex> = OnceLock::new();
    let placeholder = PLACEHOLDER.get_or_init(|| Regex::new(r"\{[A-Za-z_][^}]{0,80}\}").unwrap());
    let mut kept = Vec::new();
    let mut length = 0usize;
    for raw in custom.lines() {
        let line = trim(raw);
        let lower = casefold(line);
        if line.is_empty()
            || BANNED.iter().any(|token| lower.contains(token))
            || placeholder.is_match(line)
            || line.starts_with('#') && !HEADINGS.iter().any(|token| lower.contains(token))
        {
            continue;
        }
        kept.push(line);
        length = length.saturating_add(line.chars().count().saturating_add(1));
        if length >= 5000 {
            break;
        }
    }
    kept.join("\n").chars().take(5000).collect()
}

const DOMAIN_INVARIANT: &str = concat!(
    "RUNTIME RENDER-DOMAIN CONTRACT (machine invariant; overrides STYLE_GUIDANCE and any looser merge wording):\n",
    "Emit exactly ONE TARGET_SEGMENT for every contract covers row, in listed order. ",
    "For that segment, covers MUST equal that covers row exactly. Never split one contract row into multiple output segments and never merge two rows, even when Russian fluency would improve. ",
    "semantic_group_id never overrides render_domain_id; both are subordinate to the exact RENDER_DOMAIN_CONTRACT rows. ",
    "Keep every source atom meaning inside its own contract row; the application performs literary paragraph reflow only AFTER provenance is captured.\n"
);

/// The exact original prepare_translation_units_for_api prompt, excluding
/// context selection (the caller supplies the original filtered glossary).
pub fn coverage_prompt(atoms: &[Value], job: &str, custom: &str, glossary: &str) -> Result<String> {
    let groups = translation_atoms::groups(atoms, 8, 1400);
    let source = translation_atoms::serialize(atoms, &groups, false)?;
    let domains = translation_atoms::domain_rows(atoms);
    let covers = domains.iter().map(|row| row[1].clone()).collect::<Vec<_>>();
    let contract = serde_json::to_string(&json!({"covers":covers}))?;
    let template = template(&prompts()["translation_unit_prompt"]);
    if template.is_empty() {
        return Err("missing original translation_unit_prompt".into());
    }
    let prompt = template
        .replace("{glossary_context}", glossary)
        .replace("{style_guidance}", &unit_style(custom))
        .replace("{source_atoms}", &source)
        .replace("{source_units}", &source)
        .replace("{job_id}", job);
    let block = format!("{DOMAIN_INVARIANT}RENDER_DOMAIN_CONTRACT:\n{contract}\n\n");
    let marker = "SOURCE_ATOMS_JSON:\n";
    Ok(if prompt.contains(marker) {
        prompt.replacen(marker, &format!("{block}{marker}"), 1)
    } else {
        format!("{block}{prompt}")
    })
}
