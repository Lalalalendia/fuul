//! Canonical immutable source units and target slots. Source classification
//! only changes translation eligibility: raw text, DOM identity and hash survive.
use crate::{
    book_text::{py_space, trim, Result},
    chapter_context::{field, list, sha},
    chapter_numbers::parse_digits,
    publish_text::{provider_mark, snapshot_dom, strip_source_slots},
    translation_unicode::{casefold, nfkc},
};
use html5gum::{Token, Tokenizer};
use regex::Regex;
use serde_json::{json, Value};
use std::{collections::HashMap, sync::OnceLock};
pub const MAX_SOURCE_UNIT_CHARS: usize = 480;
pub const MAX_PROVIDER_TRANSLATION_UNITS: usize = 80;
pub const CONTENT: &str = "CONTENT";
pub const TITLE: &str = "CURRENT_CHAPTER_TITLE";
pub const BOILERPLATE: &str = "SOURCE_BOILERPLATE";
pub const NEXT: &str = "NEXT_CHAPTER_BOUNDARY";
pub fn translatable(k: &str) -> bool {
    matches!(k, CONTENT | TITLE)
}
const PROMOTION_PREFIXES: &[&str] = &[
    "最新小说",
    "最新小說",
    "本书首发",
    "本書首發",
    "记住我们",
    "記住我們",
    "记住本站",
    "記住本站",
    "记住全网最快",
    "記住全網最快",
    "самыесвежиеглав",
    "самоеновоечтение",
    "перваяпубликациякниги",
    "запомнитенас",
    "свежиеглавы",
    "latestchapters",
    "firstpublished",
];
const PROMOTION_FRAGMENTS: &[&str] = &[
    "首发",
    "首發",
    "最新章节",
    "最新章節",
    "全文阅读",
    "全文閱讀",
    "无错章节",
    "無錯章節",
    "无乱序",
    "無亂序",
    "更新不易",
    "记得分享",
    "記得分享",
    "小说站",
    "小説站",
    "最快更新",
    "толькона нашемсайте",
    "тольконашемсайте",
    "толькоздесь",
    "безпропусковиошибок",
    "верныеглавы",
    "onlyonoursite",
    "withoutmissingchapters",
];
const DOMAIN_PROMOTION_FRAGMENTS: &[&str] = &[
    "希望读者记一下我们域名",
    "希望讀者記一下我們域名",
    "看书网藏书全",
    "看書網藏書全",
    "全手打无错站",
    "全手打無錯站",
    "看书网伴你读",
    "看書網伴你讀",
    "超靠谱",
    "超靠譜",
    "超顺畅",
    "超順暢",
    "авторпроситчитателейзапомнитьнашдомен",
    "追书就上",
    "追書就上",
    "观看最快的章节更新",
    "觀看最快的章節更新",
    "看书网书库多",
    "看書網書庫多",
    "看书网藏书广",
    "看書網藏書廣",
    "任你选网站",
    "任你選網站",
    "任你读网站",
    "任你讀網站",
    "超赞网站",
    "超讚網站",
];

fn regex(s: &str) -> Regex {
    Regex::new(s).expect("constant pattern")
}
struct Policy {
    zero: Regex,
    decor: Regex,
    alnum: Regex,
    domain: Regex,
    domain_punctuation: Regex,
    end: Regex,
    hint: Regex,
    next: Regex,
    heading: Regex,
    numbers: Vec<Regex>,
}
fn policy() -> &'static Policy {
    static P: OnceLock<Policy> = OnceLock::new();
    P.get_or_init(||Policy{
        zero:regex(r"[\u{200b}-\u{200f}\u{2060}\u{feff}]"),
        decor:regex(r"[⊥⊤◆◇■□●○·•⋅丨|¦＿_~～*=+]+"),
        alnum:regex(r"[^0-9a-zа-яё\u{3400}-\u{4dbf}\u{4e00}-\u{9fff}\u{f900}-\u{faff}\u{20000}-\u{2fa1f}]+"),
        domain:regex(r"(?i)101(?:kanshu|kks|read|看書網|看书网)(?:\.[a-z]{2,})?"),
        domain_punctuation:regex(r#"[\[\]【】()（）<>《》:：/\\.!！?？,，;；'"“”‘’—–−-]+"#),
        end:regex(r"^[（(]?本章完[)）]?$"),
        hint:regex(r"(?i)^(?:溫馨提示|温馨提示)\s*[:：]?$"),
        next:regex(r"(?i)^[<\[【（(]?\s*(?:下一章|下章|下一節|下一节|下一回|下一頁|下一页|下頁|下页|next\s+chapter)(?:\s+.*|[:：>»›】\]）)].*)?$"),
        heading:regex(r"(?i)^(?:第\s*\d+\s*[章節节回卷].*|(?:глава|chapter)\s*[-_:：№#]*\s*\d+.*)$"),
        numbers:[r"第\s*(\d+)\s*[章節节回卷]",r"(?i)(?:глава|chapter)\s*[-_:：№#]*\s*(\d+)",r"(?i)(?:^|[/_\-])chapter[_\-]?(\d+)(?:\D|$)"].iter().map(|p|regex(p)).collect()
    })
}
pub(crate) fn unescape(raw: &str) -> String {
    // HTML references in a literal text value; do not interpret '<' as a tag.
    if !raw.contains('&') {
        return raw.to_owned();
    }
    let escaped = raw.replace('<', "&lt;");
    let mut out = String::new();
    for t in Tokenizer::new(escaped.as_str()).flatten() {
        if let Token::String(s) = t {
            out.push_str(&String::from_utf8_lossy(&s));
        }
    }
    out
}
pub fn normalized_noise(raw: &str) -> String {
    let p = policy();
    let n = nfkc(&unescape(raw));
    casefold(&p.zero.replace_all(&n, ""))
        .split(py_space)
        .filter(|x| !x.is_empty())
        .collect::<Vec<_>>()
        .join(" ")
}
fn heading_key(s: &str) -> String {
    policy()
        .alnum
        .replace_all(&normalized_noise(s), "")
        .into_owned()
}
fn chapter_number(s: &str) -> Option<i64> {
    let s = normalized_noise(s);
    for r in &policy().numbers {
        if let Some(c) = r.captures(&s) {
            if let Ok(n) = parse_digits(c.get(1)?.as_str()) {
                return Some(n);
            }
        }
    }
    None
}
pub fn boilerplate(raw: &str) -> bool {
    let p = policy();
    let n = normalized_noise(raw);
    let compact = p
        .decor
        .replace_all(&n, "")
        .chars()
        .filter(|c| !py_space(*c))
        .collect::<String>();
    if compact.is_empty() {
        return false;
    }
    if p.end.is_match(&compact) {
        return true;
    }
    let alnum = p.alnum.replace_all(&compact, "");
    let stripped = p.alnum.replace_all(
        n.trim_start_matches(['[', '【', '(', '（', '<', '《', '"', '“', '\'']),
        "",
    );
    let promo = PROMOTION_PREFIXES
        .iter()
        .any(|s| alnum.starts_with(s) || stripped.starts_with(s))
        || PROMOTION_FRAGMENTS
            .iter()
            .any(|s| alnum.contains(&s.replace(' ', "")));
    let domain_promo = DOMAIN_PROMOTION_FRAGMENTS
        .iter()
        .any(|s| alnum.contains(&s.replace(' ', "")));
    if p.domain.is_match(&compact) {
        let remain = p.domain.replace_all(&compact, "");
        if p.domain_punctuation.replace_all(&remain, "").is_empty() || promo || domain_promo {
            return true;
        }
    }
    promo && n.chars().count() <= 260
}
pub fn tail_hint(raw: &str) -> bool {
    policy().hint.is_match(&normalized_noise(raw))
}
pub fn next_tail(raw: &str, current: Option<i64>, next_title: &str) -> bool {
    let p = policy();
    let n = normalized_noise(raw);
    if n.is_empty() || n.chars().count() > 220 {
        return false;
    }
    if p.next.is_match(&n) {
        return true;
    }
    if !next_title.is_empty() && heading_key(&n) == heading_key(next_title) {
        return true;
    }
    let looks = if n.starts_with("===") && n.ends_with("===") {
        chapter_number(&n).is_some()
    } else {
        p.heading.is_match(&n)
    };
    looks
        && current
            .and_then(|i| i.checked_add(1))
            .is_some_and(|i| chapter_number(&n) == Some(i))
}
fn current_number(title: &str, path: &str) -> Option<i64> {
    chapter_number(title)
        .filter(|n| *n != 0)
        .or_else(|| chapter_number(path))
}
pub fn tail_start(nodes: &[String], title: &str, path: &str, next: &str) -> Option<usize> {
    let n = current_number(title, path)
        .or_else(|| nodes.iter().take(3).find_map(|s| chapter_number(s)));
    nodes
        .iter()
        .enumerate()
        .skip(usize::from(nodes.len() > 1))
        .find(|(_, s)| next_tail(s, n, next))
        .map(|(i, _)| i)
}
pub fn classify_text(text: &str) -> Value {
    let (kind, reason) = if boilerplate(text) {
        (BOILERPLATE, "scraper_or_site_boilerplate")
    } else if policy().next.is_match(&normalized_noise(text)) {
        (NEXT, "explicit_next_chapter_marker")
    } else {
        (CONTENT, "translatable_content")
    };
    json!({"kind":kind,"reason":reason})
}
/// Exact Python Unicode-code-point split including its separator priority
/// and hard length bound. Every code point remains in its original order.
pub fn split(text: &str, cap: usize) -> Result<Vec<String>> {
    if cap == 0 {
        return Err("max_chars must be positive".into());
    }
    let chars = text.chars().collect::<Vec<_>>();
    if chars.len() <= cap {
        return Ok(vec![text.to_owned()]);
    }
    let separators = [
        "\n\n", ". ", "! ", "? ", "… ", "。", "！", "？", "; ", ", ", " ",
    ]
    .map(|s| s.chars().collect::<Vec<_>>());
    let mut start = 0;
    let mut out = Vec::new();
    while chars.len() - start > cap {
        let min = start + (cap / 2).max(1);
        let max = start + cap;
        let search_end = (max + 1).min(chars.len());
        let mut boundary = 0;
        for sep in &separators {
            if search_end < sep.len() || min > search_end - sep.len() {
                continue;
            }
            if let Some(pos) = (min..=search_end - sep.len())
                .rev()
                .find(|&i| chars[i..i + sep.len()] == sep[..])
            {
                let candidate = pos + sep.len();
                if candidate <= max {
                    boundary = boundary.max(candidate);
                }
            }
        }
        if boundary <= start {
            boundary = max;
        }
        out.push(chars[start..boundary].iter().collect());
        start = boundary;
    }
    out.push(chars[start..].iter().collect());
    Ok(out)
}
fn analyze(
    raw: &str,
    path: &str,
    title: &str,
    next: &str,
) -> (String, Vec<crate::publish_text::DomSlot>, Vec<Value>) {
    let (derived, slots) = snapshot_dom(raw);
    let title = if title.is_empty() {
        derived
    } else {
        title.to_owned()
    };
    let nodes = slots.iter().map(|s| s.text.clone()).collect::<Vec<_>>();
    let n = current_number(&title, path);
    let tail = tail_start(&nodes, &title, path, next);
    let heading = slots.iter().position(|s| {
        matches!(s.parent.as_str(), "h1" | "h2" | "h3")
            && (n.is_none()
                || chapter_number(&s.text) == n
                || heading_key(&s.text) == heading_key(&title))
    });
    let decisions=slots.iter().enumerate().map(|(i,s)|{
        let (kind,reason)=if tail.is_some_and(|t|i>=t){(NEXT,"appended_next_chapter_tail")}else if i+1==slots.len()&&tail_hint(&s.text){(BOILERPLATE,"tail_site_hint_label")}else if boilerplate(&s.text){(BOILERPLATE,"scraper_or_promotion_watermark")}else if heading==Some(i){(TITLE,"current_chapter_heading")}else{(CONTENT,"narrative_content")};
        json!({"text_node_index":i,"text":s.text,"unit_kind":kind,"classification_reason":reason,"translatable":translatable(kind),"classification_confidence":1.0})
    }).collect();
    (title, slots, decisions)
}
pub fn classify_nodes(raw: &str, path: &str, title: &str, next: &str) -> Vec<Value> {
    analyze(raw, path, title, next).2
}
pub fn strip_noise(raw: &str, path: &str, title: &str, next: &str) -> (String, Vec<Value>) {
    strip_source_slots(raw, &classify_nodes(raw, path, title, next))
}
pub fn snapshot(document: &str, raw: &str, path: &str, next: &str) -> Value {
    let (title, slots, decisions) = analyze(raw, path, "", next);
    let mut units = Vec::new();
    let mut order = 0usize;
    for (i, (slot, decision)) in slots.iter().zip(&decisions).enumerate() {
        let mut start = 0usize;
        let mut piece_index = 0usize;
        for piece in split(&slot.text, MAX_SOURCE_UNIT_CHARS).expect("constant positive cap") {
            let end = start + piece.chars().count();
            if !trim(&piece).is_empty() {
                let index = units.len();
                let trans = decision["translatable"].as_bool().unwrap_or(false);
                units.push(json!({"source_unit_id":format!("{document}:{index:06}"),"raw_unit_id":format!("{document}:raw:{i:06}:{piece_index:04}"),"unit_index":index,"text_node_index":i,"piece_index":piece_index,"char_start":start,"char_end":end,"source_text":piece,"source_text_hash":sha(&piece),"dom_path":format!("{}#piece={piece_index}",slot.path),"unit_kind":decision["unit_kind"],"classification_reason":decision["classification_reason"],"classification_confidence":1.0,"translation_order":if trans{Some(order)}else{None}}));
                if trans {
                    order += 1;
                }
                piece_index += 1;
            }
            start = end;
        }
    }
    let selected = units
        .iter()
        .filter(|u| translatable(u["unit_kind"].as_str().unwrap_or("")))
        .collect::<Vec<_>>();
    json!({"document_id":document,"title":title,"visible_text_nodes":slots.iter().map(|s|&s.text).collect::<Vec<_>>(),"source_units":units,"translatable_source_units":selected})
}
pub fn prepare_source(raw: &str, document: &str, path: &str, durable: Option<&[Value]>) -> Value {
    let hash = sha(raw);
    let id = if document.is_empty() {
        format!("prepared:{}", sha(&format!("{path}\0{hash}")))
    } else {
        document.to_owned()
    };
    let mut out = if let Some(units) = durable {
        let mut by_node = HashMap::<i64, Vec<(i64, String)>>::new();
        let mut order = Vec::new();
        let mut title = String::new();
        for u in units {
            let i = u["text_node_index"].as_i64().unwrap_or(0);
            if !by_node.contains_key(&i) {
                order.push(i);
            }
            let text = field(u, "source_text");
            by_node
                .entry(i)
                .or_default()
                .push((u["piece_index"].as_i64().unwrap_or(0), text.clone()));
            if u["unit_kind"] == TITLE {
                title.push_str(&text);
            }
        }
        let nodes = order
            .into_iter()
            .map(|i| {
                let v = by_node.get_mut(&i).unwrap();
                v.sort();
                v.iter().map(|(_, s)| s.as_str()).collect::<String>()
            })
            .collect::<Vec<_>>();
        let selected = units
            .iter()
            .filter(|u| translatable(u["unit_kind"].as_str().unwrap_or("")))
            .collect::<Vec<_>>();
        json!({"document_id":id,"title":title,"visible_text_nodes":nodes,"source_units":units,"translatable_source_units":selected})
    } else {
        snapshot(&id, raw, path, "")
    };
    out["source_hash"] = json!(hash);
    out["original_path"] = json!(path);
    out
}
pub fn prepare_target(raw: &str) -> Value {
    let (_, slots) = snapshot_dom(raw);
    let texts = slots.iter().map(|s| &s.text).collect::<Vec<_>>();
    let target_slots = slots
        .iter()
        .enumerate()
        .map(|(i, s)| json!({"target_slot_id":format!("TGT_{i:06}"),"text":s.text}))
        .collect::<Vec<_>>();
    let signatures = slots
        .iter()
        .map(|s| {
            let text = trim(&s.text);
            json!([s.tag_path, s.parent, s.ordinal, text.chars().count(), text])
        })
        .collect::<Vec<_>>();
    let combined = texts
        .iter()
        .map(|s| s.as_str())
        .collect::<Vec<_>>()
        .join("\n");
    let residue=combined.chars().filter(|c|matches!(c,'\u{3400}'..='\u{4dbf}'|'\u{4e00}'..='\u{9fff}'|'\u{f900}'..='\u{faff}'|'\u{3040}'..='\u{30ff}'|'\u{ac00}'..='\u{d7af}'|'\u{20000}'..='\u{2ee5f}'|'\u{2f800}'..='\u{2fa1f}'|'\u{30000}'..='\u{323af}')).map(|c|c.to_string()).collect::<Vec<_>>();
    json!({"target_hash":sha(raw),"visible_text_nodes":texts,"target_slots":target_slots,"slot_signature":signatures,"combined_text":combined,"cjk_residue":residue})
}
pub fn provider_bundle(raw: &str) -> (String, Vec<Value>) {
    provider_mark(raw)
}
/// Request-local count; overlarge single groups are handled by the executor.
pub fn estimate_requests(raw: &str, cap: usize) -> Result<usize> {
    if cap == 0 {
        return Err("max units must be positive".into());
    }
    Ok(provider_bundle(raw).1.len().div_ceil(cap))
}
