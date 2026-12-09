//! Bounded legacy paragraph-balance repair. Regex lookahead is represented
//! by explicit delimiter scans rather than backtracking on provider text.
use regex::Regex;
use std::sync::OnceLock;

struct Patterns {
    opening: Regex,
    close: Regex,
    tail: Regex,
    containers: Regex,
    p_tokens: Regex,
    missing: Regex,
    previous: Regex,
    empty: Regex,
}

fn patterns() -> &'static Patterns {
    static RE: OnceLock<Patterns> = OnceLock::new();
    RE.get_or_init(|| {
        let containers = "body|div|article|section|blockquote|li|td|th";
        Patterns {
            opening: Regex::new(r"(?i)<p(?:\s+[^>]*)?>").unwrap(),
            close: Regex::new(r"(?i)</p>|<p(?:\s|>)|</(?:div|body|section|article|h[1-6])").unwrap(),
            tail: Regex::new(&format!(r"(?i)</p>|</(?:{containers})>")).unwrap(),
            containers: Regex::new(&format!(r"(?i)<(?:{containers})\b[^>]*>")).unwrap(),
            p_tokens: Regex::new(r"(?i)<p(?:\s|>)|</p>").unwrap(),
            missing: Regex::new(r"(?is)(</p>|<body>|<div>|<blockquote>)(\s*[^<\s][^<]*)(</p>|</div>|</body>|<blockquote>)").unwrap(),
            previous: Regex::new(r"(?i)<p(\s+[^>]*?)?>").unwrap(),
            empty: Regex::new(r"(?i)<p[^>]*>\s*</p>").unwrap(),
        }
    })
}

fn fix_closes(raw: &str, stops: &Regex) -> String {
    let p = patterns();
    let mut out = String::new();
    let mut cursor = 0;
    for open in p.opening.find_iter(raw) {
        if open.start() < cursor {
            continue;
        }
        let Some(stop) = stops.find_at(raw, open.end()) else {
            continue;
        };
        if stop.as_str().eq_ignore_ascii_case("</p>") {
            continue;
        }
        out.push_str(&raw[cursor..stop.start()]);
        out.push_str("</p>");
        cursor = stop.start();
    }
    out.push_str(&raw[cursor..]);
    out
}

fn fix_heads(raw: &str) -> String {
    let p = patterns();
    let mut out = String::new();
    let mut cursor = 0;
    for open in p.containers.find_iter(raw) {
        if open.start() < cursor {
            continue;
        }
        let Some(stop) = p.p_tokens.find_at(raw, open.end()) else {
            continue;
        };
        if !stop.as_str().eq_ignore_ascii_case("</p>") || open.end() == stop.start() {
            continue;
        }
        out.push_str(&raw[cursor..open.end()]);
        out.push_str("<p>");
        out.push_str(&raw[open.end()..stop.end()]);
        cursor = stop.end();
    }
    out.push_str(&raw[cursor..]);
    out
}

fn fix_orphan(raw: &str) -> String {
    let p = patterns();
    let Some(m) = p.missing.captures(raw) else {
        return raw.to_owned();
    };
    let start = m.get(0).expect("entire match").start();
    let body = m.get(2).expect("orphan content");
    let opening = p.previous.captures_iter(&raw[..start]).last().map_or_else(
        || "<p>".to_owned(),
        |last| format!("<p{}>", last.get(1).map_or("", |v| v.as_str())),
    );
    // The following boundary is a lookahead in Python; keep it unchanged.
    format!(
        "{}{}{}{}{}",
        &raw[..body.start()],
        opening,
        body.as_str(),
        "</p>",
        &raw[body.end()..]
    )
}

pub(super) fn repair(raw: &str) -> String {
    let p = patterns();
    let mut content = fix_heads(&fix_closes(raw, &p.tail));
    for _ in 0..5 {
        let next = fix_orphan(&fix_closes(&content, &p.close));
        if next == content {
            break;
        }
        content = next;
    }
    p.empty.replace_all(&content, "").into_owned()
}
