//! Native deterministic branch of the legacy TXT wizard. Optional Microsoft
//! Recognizers is deliberately not substituted with a different recognizer.
use crate::{
    book_text::{py_space, trim, Result},
    chapter_numbers::{decimal_digit, parse_digits},
    epub_export,
    txt_structure::{lines, Boundary, Editor},
};
use regex::Regex;
use serde_json::{json, Value};
use std::{
    collections::{BTreeSet, HashMap},
    path::Path,
    sync::OnceLock,
};
use unicode_normalization::UnicodeNormalization;
const CJK: &str = "[0-9零一二三四五六七八九十百千万两]+";
const CONTEXT: &str = "__CONTEXT_INDENT_ANALYSIS__";
fn regex(pattern: &str) -> Regex {
    Regex::new(pattern).expect("constant pattern")
}
fn cjk_digit(c: char) -> Option<i64> {
    match c {
        '〇' => Some(0),
        '两' | '兩' => Some(2),
        _ => "零一二三四五六七八九"
            .chars()
            .position(|v| v == c)
            .map(|i| i as i64),
    }
}

fn cjk_number(s: &str) -> Option<i64> {
    if s.chars().all(|c| decimal_digit(c).is_some()) {
        return parse_digits(s).ok();
    }
    let (mut total, mut section, mut number) = (0i64, 0i64, 0i64);
    for c in s.chars() {
        if let Some(value) = cjk_digit(c) {
            number = value;
            continue;
        }
        match c {
            '十' | '百' | '千' => {
                let u = match c {
                    '十' => 10,
                    '百' => 100,
                    _ => 1000,
                };
                section = section.checked_add(number.max(1) * u)?;
                number = 0;
            }
            '万' | '萬' | '亿' | '億' => {
                let u = if matches!(c, '万' | '萬') {
                    10000
                } else {
                    100000000
                };
                section = section.checked_add(number)?;
                total = total.checked_add(section.max(1).checked_mul(u)?)?;
                section = 0;
                number = 0;
            }
            _ => {}
        }
    }
    total.checked_add(section)?.checked_add(number)
}
fn english(s: &str) -> Option<i64> {
    let s = s.to_lowercase().replace('-', " ");
    let (mut total, mut current, mut saw) = (0i64, 0i64, false);
    let units = [
        "zero",
        "one",
        "two",
        "three",
        "four",
        "five",
        "six",
        "seven",
        "eight",
        "nine",
        "ten",
        "eleven",
        "twelve",
        "thirteen",
        "fourteen",
        "fifteen",
        "sixteen",
        "seventeen",
        "eighteen",
        "nineteen",
    ];
    let tens = [
        "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety",
    ];
    for w in s
        .split(|c: char| !c.is_ascii_alphabetic())
        .filter(|w| !w.is_empty())
    {
        if let Some(i) = units.iter().position(|v| *v == w) {
            current = current.checked_add(i as i64)?;
            saw = true;
        } else if let Some(i) = tens.iter().position(|v| *v == w) {
            current = current.checked_add((i as i64 + 2) * 10)?;
            saw = true;
        } else if w == "hundred" {
            current = current.max(1).checked_mul(100)?;
            saw = true;
        } else if matches!(w, "thousand" | "million") {
            total = total.checked_add(current.max(1).checked_mul(if w == "thousand" {
                1000
            } else {
                1000000
            })?)?;
            current = 0;
            saw = true;
        }
    }
    if saw {
        total.checked_add(current)
    } else {
        None
    }
}
fn roman(s: &str) -> Option<i64> {
    let (mut total, mut prev) = (0, 0);
    for c in s.to_ascii_lowercase().chars().rev() {
        let v = match c {
            'i' => 1,
            'v' => 5,
            'x' => 10,
            'l' => 50,
            'c' => 100,
            'd' => 500,
            'm' => 1000,
            _ => return None,
        };
        if v < prev {
            total -= v;
        } else {
            total += v;
            prev = v;
        }
    }
    (total > 0).then_some(total)
}
pub fn number(title: &str) -> Option<i64> {
    static PAT: OnceLock<Vec<Regex>> = OnceLock::new();
    let p =
        PAT.get_or_init(|| {
            [
        r"(?i)\b(?:chapter|ch\.?|chap\.?|episode|part|vol\.?|volume|book)\b\D{0,6}(\d{1,8})\b",
        r"第\s*(\d{1,8})\s*(?:章|回|节|節)?\b",
        r"제\s*(\d{1,8})\s*(?:장|편)?\b",
        r"第\s*([0-9零〇一二三四五六七八九十百千万兩两萬亿億]+)\s*(?:章|回|节|節)?\b",
        r"(?i)\b(?:chapter|ch\.?|chap\.?)\b\W*([ivxlcdm]{1,12})\b",
        r"(?i)\b(?:chapter|ch\.?|chap\.?)\b\W*([a-z][a-z\s-]{0,60})",
        r"\b\d{4}[-/.]\d{1,2}[-/.]\d{1,2}\b",
        r"\b\d{1,2}:\d{2}\b",
        r"\d+",
    ].iter().map(|p|regex(p)).collect()
        });
    let s: String = title.nfkc().collect();
    let s = trim(&s);
    if s.is_empty() {
        return None;
    }
    for i in 0..6 {
        if let Some(m) = p[i].captures(s) {
            let t = m.get(1)?.as_str();
            let n = match i {
                0..=2 => parse_digits(t).ok(),
                3 => cjk_number(t),
                4 => roman(t),
                _ => english(t),
            };
            if n.is_some() {
                return n;
            }
        }
    }
    let low = s.to_lowercase();
    if s.chars().count() > 160
        || low.contains("http://")
        || low.contains("https://")
        || low.contains('%')
        || p[6].is_match(s)
        || p[7].is_match(s)
    {
        return None;
    }
    p[8].find_iter(s)
        .find(|m| m.as_str().chars().count() <= 6)
        .and_then(|m| parse_digits(m.as_str()).ok())
}
pub fn replace_number(title: &str, new_number: i64) -> String {
    static CJK_RE: OnceLock<Regex> = OnceLock::new();
    static DIGITS: OnceLock<Regex> = OnceLock::new();
    let m = CJK_RE
        .get_or_init(|| {
            regex(r"(第|제)\s*([0-9零一二三四五六七八九十百千万两]+)\s*([章节回장편]?)")
        })
        .captures(title)
        .and_then(|m| m.get(2))
        .or_else(|| DIGITS.get_or_init(|| regex(r"\d+")).find(title));
    if let Some(m) = m {
        format!("{}{new_number}{}", &title[..m.start()], &title[m.end()..])
    } else {
        format!("({new_number}) {title}")
    }
}
fn physics(indices: &[usize], offset: &[usize]) -> i64 {
    if indices.len() < 3 {
        return 0;
    }
    let mut last = 0;
    let mut max = 0;
    for &i in indices {
        max = max.max(offset[i] - offset[last]);
        last = i;
    }
    let total = *offset.last().unwrap();
    max = max.max(total - offset[last]);
    let avg = total as f64 / (indices.len() + 1) as f64;
    let ratio = max as f64 / if avg == 0.0 { 1.0 } else { avg };
    let mut score = 100;
    if ratio > 15.0 {
        score -= 70;
    } else if ratio > 7.0 {
        score -= 40;
    }
    if avg > 100000.0 {
        score -= 30;
    }
    if avg < 500.0 {
        score -= 20;
    }
    score.max(0)
}
fn semantic(lines: &[&str], pattern: &str) -> (i64, usize) {
    static P: OnceLock<Vec<Regex>> = OnceLock::new();
    let p=P.get_or_init(||[
        r"(章|回|节|節|卷|篇|话|話|集|部)",
        r"(?i)\b(chapter|ch\.?|chap\.?|episode|part|vol\.?|volume|book|глава)\b",
        r"第\s*[0-9零〇一二三四五六七八九十百千万兩两萬亿億]+\s*(次|步|个|個|位|种|種|条|條|项|項|天|年|月|日|周|週|分钟|分鐘|小时|小時|秒|页|頁|米|公斤|名|人)(?:$|[\s，,。．.!！?？:：;；、\)\]】」』”\x22'<>])",
        r"^第[一二三四五六七八九十两兩0-9]+(?:次|步|个|個|位|种|種|条|條|项|項)",
    ].iter().map(|p|regex(p)).collect());
    let (mut bad, mut anti) = (0usize, 0usize);
    let mut nums = Vec::new();
    let mut unique = BTreeSet::new();
    for line in lines {
        let marker = p[0].is_match(line) || p[1].is_match(line);
        if !marker {
            bad += 1;
            if p[2].is_match(line) || p[3].is_match(line) {
                anti += 1;
            }
        }
        if let Some(n) = number(line) {
            nums.push(n);
            unique.insert(n);
        }
    }
    if nums.is_empty() {
        return (-100, 0);
    }
    let hits = lines.len();
    let count = unique.len();
    let mut score = (20.0 * (hits as f64).ln_1p()) as i64;
    if count >= 3 {
        let span = (*unique.last().unwrap() as i128 - *unique.first().unwrap() as i128 + 1).max(1);
        score += (100.0 * count as f64 / span as f64) as i64;
        if span == count as i128 {
            score += 50;
        }
    } else {
        score += 10;
    }
    let ratio = |n: usize, den: usize, weight: f64| (weight * n as f64 / den as f64) as i64;
    score -= ratio(hits - nums.len(), hits, 100.0);
    let suffix = p[0].is_match(pattern);
    if !suffix {
        score -= ratio(bad, hits, 100.0);
        score -= ratio(anti, hits, 300.0);
    }
    if nums.len() >= 3 {
        let (mut inc, mut dec, mut eq) = (0, 0, 0);
        for pair in nums.windows(2) {
            if pair[1] > pair[0] {
                inc += 1;
            } else if pair[1] < pair[0] {
                dec += 1;
            } else {
                eq += 1;
            }
        }
        let k = nums.len() - 1;
        score += ratio(inc, k, 100.0);
        score -= ratio(dec, k, 200.0);
        score -= ratio(eq, k, 100.0);
    }
    if anti >= 5 && !suffix {
        score -= 100;
    }
    (score, count)
}
fn increment(map: &mut HashMap<String, (usize, usize)>, key: String, order: usize) {
    let v = map.entry(key).or_insert((0, order));
    v.0 += 1;
}
fn top(map: HashMap<String, (usize, usize)>) -> Vec<(String, usize)> {
    let mut v = map.into_iter().collect::<Vec<_>>();
    v.sort_by_key(|(_, (count, first))| (std::cmp::Reverse(*count), *first));
    v.into_iter().take(5).map(|(k, (n, _))| (k, n)).collect()
}
fn display(p: &str) -> String {
    trim(
        &p.replace(CJK, "[Число]")
            .replace(r"\d+", "[Число]")
            .replace('^', "[Начало] ")
            .replace(r"\s*", " ")
            .replace('\\', ""),
    )
    .to_owned()
}
fn marker_candidates(ls: &[&str]) -> (BTreeSet<String>, usize, usize) {
    let total = ls.len();
    let mut sample = (0..total.min(5000)).collect::<BTreeSet<_>>();
    if total > 15000 {
        let mid = total / 2;
        sample.extend(mid - 2500..mid + 2500);
        sample.extend(total - 5000..total);
    }
    let di = regex(&format!(r"^(第)\s*({CJK})\s*([章节回]?)"));
    let zhan = regex(&format!(r"^([章节回卷])\s*({CJK})"));
    let (mut numeric, mut starts) = (HashMap::new(), HashMap::new());
    let (mut indent_hits, mut potential) = (0usize, 0usize);
    for i in sample {
        let line = ls[i];
        let l = line.trim_start_matches(py_space);
        if l.is_empty() || l.chars().count() > 300 {
            continue;
        }
        if let Some(m) = di.captures(l) {
            increment(&mut numeric, format!("{}...{}", &m[1], &m[3]), i);
        } else if let Some(m) = zhan.captures(l) {
            increment(&mut numeric, format!("{}...", &m[1]), i);
        }
        if let Some(w) = l.split_whitespace().next() {
            if w.chars().count() > 1 || w.chars().any(|c| ('\u{4e00}'..='\u{9fff}').contains(&c)) {
                increment(&mut starts, w.to_owned(), i);
            }
        }
        if !indent(line) && l.chars().count() > 2 {
            potential += 1;
            if ls.get(i + 1).is_some_and(|s| indent(s)) {
                indent_hits += 1;
            }
        }
    }
    let mut candidates =
        BTreeSet::from([r"^\d+\.?\s*$".to_owned(), r"^[章卷回节]\s*\d+".to_owned()]);
    // CPython 3.13 rejects the original ^(?i)chapter / ^(?i)глава patterns;
    // repeated first-word candidates below are still valid, as in the original.
    for (p, _) in top(numeric) {
        if let Some((pre, suffix)) = p.split_once("...") {
            let p = if pre == "第" && !suffix.is_empty() {
                format!(r"^第\s*{CJK}\s*{}", regex::escape(suffix))
            } else {
                format!(r"^{}\s*{CJK}", regex::escape(pre))
            };
            candidates.insert(p);
        }
    }
    for (word, count) in top(starts) {
        if count >= 2 {
            candidates.insert(format!(r"^{}\s", regex::escape(&word)));
        }
    }
    (candidates, potential, indent_hits)
}

fn indent(s: &str) -> bool {
    s.chars().next().is_some_and(py_space)
}

pub fn discover(text: &str) -> Vec<Value> {
    let ls = lines(text);
    let total = ls.len();
    let (candidates, potential, indent_hits) = marker_candidates(&ls);
    let mut offset = vec![0usize];
    for l in &ls {
        offset.push(offset.last().unwrap() + l.chars().count() + 1);
    }
    let mut result = Vec::new();
    if potential > 0 && indent_hits as f64 / potential as f64 > 0.4 {
        let indices = (0..total.saturating_sub(1))
            .filter(|&i| {
                !indent(ls[i])
                    && trim(ls[i]).chars().count() > 1
                    && !trim(ls[i + 1]).is_empty()
                    && indent(ls[i + 1])
            })
            .collect::<Vec<_>>();
        let score = physics(&indices, &offset);
        if score > 0 {
            result.push(json!({"score":score+300,"uniq_cnt":indices.len(),"hits":indices.len(),"tuple":["Контекст (Нет отступа перед 　　)",CONTEXT,"context_indent"],"name":"Контекст (Нет отступа перед 　　)"}));
        }
    }
    for pattern in candidates {
        let Ok(re) = regex::RegexBuilder::new(&pattern)
            .case_insensitive(true)
            .build()
        else {
            continue;
        };
        let indices = ls
            .iter()
            .enumerate()
            .filter(|(_, l)| re.find(trim(l)).is_some_and(|m| m.start() == 0))
            .map(|(i, _)| i)
            .collect::<Vec<_>>();
        let phys = physics(&indices, &offset);
        if phys <= 0 {
            continue;
        }
        let matched = indices.iter().map(|&i| trim(ls[i])).collect::<Vec<_>>();
        let (sem, count) = semantic(&matched, &pattern);
        if sem < 0 {
            continue;
        }
        let label = display(&pattern);
        result.push(json!({"score":phys+sem,"uniq_cnt":count,"hits":indices.len(),"tuple":[label,pattern,"direct_regex"],"name":label}));
    }
    result.sort_by(|a, b| {
        b["score"]
            .as_i64()
            .cmp(&a["score"].as_i64())
            .then_with(|| b["uniq_cnt"].as_u64().cmp(&a["uniq_cnt"].as_u64()))
            .then_with(|| a["hits"].as_u64().cmp(&b["hits"].as_u64()))
            .then_with(|| a["tuple"][1].as_str().cmp(&b["tuple"][1].as_str()))
    });
    result.truncate(30);
    result
}
fn escape(s: &str) -> String {
    s.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
}
/// User-selected TOC, not automatically accepted marker suggestions.
/// Escape literal text before creating XHTML (fixes legacy unescaped '&'/'<').
pub fn generate_epub(
    text: &str,
    boundaries: Vec<Boundary>,
    renumber: bool,
    output: &Path,
    title: &str,
    uuid: &str,
) -> Result<usize> {
    if boundaries.is_empty() {
        return Err("no TXT chapter boundaries".into());
    }
    let editor = Editor::new(text, boundaries)?;
    let mut chapters = Vec::new();
    for (i, (mut title, content)) in editor.assemble().into_iter().enumerate() {
        if renumber
            && !matches!(
                title.as_str(),
                "Начало / Предисловие" | "Начало / Метаданные"
            )
        {
            title = replace_number(&title, (i + 1) as i64);
        }
        if trim(&content).is_empty() && title.is_empty() {
            continue;
        }
        let paragraphs = lines(&content)
            .into_iter()
            .map(trim)
            .filter(|s| !s.is_empty())
            .map(|s| format!("<p>{}</p>", escape(s)))
            .collect::<String>();
        let escaped = escape(&title);
        let html=format!("<?xml version='1.0' encoding='utf-8'?>\n<html xmlns=\"http://www.w3.org/1999/xhtml\">\n<head><title>{escaped}</title></head>\n<body>\n<h1>{escaped}</h1>\n{paragraphs}\n</body></html>");
        chapters.push(epub_export::Chapter {
            filename: format!("chapter_{}.xhtml", i + 1),
            content: html,
            title,
        });
    }
    let count = chapters.len();
    epub_export::create(
        output,
        &epub_export::Book {
            title: title.to_owned(),
            author: "Импортировано из TXT".into(),
            language: "ru".into(),
            uuid: uuid.to_owned(),
            chapters,
            resources: Vec::new(),
            cover: None,
        },
    )?;
    Ok(count)
}
