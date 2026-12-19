//! Deterministic reference text cleanup; no browser or storage dependency.
use crate::text_whitespace::{py_space, trim};
use crate::translation_unicode::nfkc;
use regex::Regex;
use std::sync::OnceLock;

pub(super) fn normalize(raw: &str) -> String {
    static SPACE: OnceLock<Regex> = OnceLock::new();
    static BLANK: OnceLock<Regex> = OnceLock::new();
    let raw = raw.replace('\u{a0}', " ");
    let s = SPACE
        .get_or_init(|| Regex::new(r"[ \t\r\f\x0b]+").unwrap())
        .replace_all(&raw, " ");
    trim(
        &BLANK
            .get_or_init(|| Regex::new(r"\n{3,}").unwrap())
            .replace_all(&s, "\n\n"),
    )
    .to_owned()
}

fn line_whitespace(raw: &str) -> String {
    const BAD: &[&str] = &[
        "101kks.com",
        "請記住",
        "记住",
        "網站",
        "网站",
        "章節更新",
        "章节更新",
        "觀看最快",
        "观看最快",
        "最快的章節",
        "最快的章节",
    ];
    let mut out = Vec::new();
    for line in raw.lines() {
        let line = line
            .trim_start_matches(|c| {
                py_space(c)
                    || ('\u{2000}'..='\u{200f}').contains(&c)
                    || matches!(c, '\u{202f}' | '\u{205f}' | '\u{3000}' | '\u{feff}')
            })
            .replace(['\u{200b}', '\u{feff}'], "");
        let key = nfkc(&line).to_lowercase();
        if BAD.iter().any(|bad| key.contains(bad)) {
            continue;
        }
        let line = trim(&line);
        if !line.is_empty() || out.last().is_some_and(|s: &String| !s.is_empty()) {
            out.push(line.to_owned());
        }
    }
    trim(&out.join("\n")).to_owned()
}

fn title_key(value: &str) -> String {
    nfkc(value)
        .chars()
        .filter(|c| {
            !py_space(*c)
                && !"·•-—–:：,，。.!！?？()（）[]【】<>《》“”\"'".contains(*c)
                && !matches!(*c, '~' | '\x60')
        })
        .flat_map(char::to_lowercase)
        .collect()
}

fn similar_title(line: &str, title: &str) -> bool {
    if title.is_empty() {
        return false;
    }
    let key = title_key(line);
    key == title
        || ((key.contains(title) || title.contains(&key))
            && key.chars().count() >= (title.chars().count() * 6 / 10).max(6))
}

fn strip_leading_title(raw: &str, title: &str) -> String {
    static META: OnceLock<Regex> = OnceLock::new();
    let meta = META.get_or_init(|| {
        Regex::new(r"(?i)^\s*(\d{4}[-/.]\d{1,2}[-/.]\d{1,2}).{0,20}(作者|author|作\s*者)\s*[:：]")
            .unwrap()
    });
    let key = title_key(title);
    let lines = raw
        .lines()
        .enumerate()
        .filter(|(i, line)| *i >= 6 || (!meta.is_match(line) && !similar_title(line, &key)))
        .map(|(_, line)| line)
        .collect::<Vec<_>>();
    trim(&lines.join("\n")).to_owned()
}

fn deduplicate(raw: &str) -> String {
    let lines = raw.lines().collect::<Vec<_>>();
    if lines.len() >= 4
        && lines
            .chunks_exact(2)
            .all(|pair| trim(pair[0]) == trim(pair[1]))
    {
        return normalize(
            &lines
                .iter()
                .step_by(2)
                .copied()
                .collect::<Vec<_>>()
                .join("\n"),
        );
    }
    let norm = normalize(raw);
    let count = norm.chars().count();
    if count > 400 && count % 2 == 0 {
        if let Some((middle, _)) = norm.char_indices().nth(count / 2) {
            if norm[..middle] == norm[middle..] {
                return trim(&norm[..middle]).to_owned();
            }
        }
    }
    raw.to_owned()
}

fn reader_noise(line: &str) -> bool {
    const NAV: &[&str] = &[
        "上一章",
        "下一章",
        "上一节",
        "下一节",
        "上一節",
        "下一節",
        "上一页",
        "下一页",
        "上页",
        "下页",
        "上一頁",
        "下一頁",
        "上頁",
        "下頁",
        "目录",
        "目錄",
        "返回目录",
        "返回目錄",
        "章节目录",
        "章節目錄",
        "加入书签",
        "加入書籤",
        "收藏本章",
        "回到顶部",
        "回到頂部",
        "首页",
        "首頁",
        "书页",
        "書頁",
    ];
    static URL: OnceLock<Regex> = OnceLock::new();
    static SITE: OnceLock<regex::RegexSet> = OnceLock::new();
    let compact = line.chars().filter(|c| !py_space(*c)).collect::<String>();
    if NAV.contains(&compact.as_str()) {
        return true;
    }
    if URL.get_or_init(|| Regex::new(r"(?i)^\s*(?:https?://\S+|www\.\S+|(?:[a-z0-9][a-z0-9-]{1,62}\.)+(?:com|net|org|cc|tw|cn)(?:/\S*)?)\s*$").unwrap()).is_match(line) {
        return true;
    }
    line.chars().count() <= 220
        && SITE.get_or_init(|| regex::RegexSet::new([
            r"(?i)^\s*(?:请|請).{0,18}(?:收藏|记住|記住|牢记|牢記).{0,24}(?:本站|本网站|本網站|网址|網址|域名|书签|書籤).{0,100}$",
            r"(?i)^\s*(?:本站|本书|本書).{0,30}(?:首发|首發|最新网址|最新網址|最新域名|无弹窗|無彈窗|免费阅读|免費閱讀|阅读地址|閱讀地址).{0,100}$",
            r"(?i)^\s*(?:最新网址|最新網址|最新域名|备用网址|備用網址|备用域名|備用域名).{0,120}$",
            r"(?i)^\s*(?:手机用户|手機用戶|移动用户|移動用戶).{0,60}(?:浏览|瀏覽|阅读|閱讀|访问|訪問).{0,80}$",
            r"(?i)^\s*(?:本章未完|本章未完結|本章未完结).{0,80}(?:下一页|下一頁|继续阅读|繼續閱讀).{0,80}$",
            r"(?i)^\s*(?:推荐地址|推薦地址|阅读地址|閱讀地址)\s*[:：]?.{0,30}(?:https?://|www\.|[a-z0-9-]+\.(?:com|net|org|cc|tw|cn)).{0,80}$",
            r"(?i)^\s*(?:温馨提示|溫馨提示)\s*[:：].{0,100}(?:本站|网站|網站|阅读|閱讀|收藏|域名|书签|書籤).{0,80}$",
            r"(?i)^\s*(?:章节错误|章節錯誤|章节报错|章節報錯|章节举报|章節舉報)\s*[:：]?\s*$",
        ]).unwrap()).is_match(line)
}

fn promo_tail(line: &str) -> &str {
    const MARKERS: &[&str] = &[
        "请收藏本站",
        "請收藏本站",
        "请记住本站",
        "請記住本站",
        "记住本站域名",
        "記住本站域名",
        "本书首发",
        "本書首發",
        "最新网址",
        "最新網址",
        "最新域名",
    ];
    static DOMAIN: OnceLock<Regex> = OnceLock::new();
    let domain = DOMAIN.get_or_init(|| {
        Regex::new(r"(?i)(?:https?://|www\.)|(?:[a-z0-9][a-z0-9-]{1,62}\.)+(?:com|net|org|cc|tw|cn|com\.cn|net\.cn)\b").unwrap()
    });
    let best = MARKERS
        .iter()
        .filter_map(|marker| line.find(marker))
        .filter(|&pos| {
            let prefix = trim(&line[..pos]);
            let tail = trim(&line[pos..]);
            prefix
                .chars()
                .last()
                .is_some_and(|c| "。！？!?…」』”’）)】]".contains(c))
                && (reader_noise(tail) || domain.is_match(tail))
        })
        .min();
    best.map_or(line, |pos| trim(&line[..pos]))
}

fn common_reader(raw: &str) -> String {
    let mut out = Vec::new();
    let mut blank = false;
    for line in raw.lines().map(trim) {
        if line.is_empty() {
            blank = !out.is_empty();
            continue;
        }
        if reader_noise(line) {
            continue;
        }
        let line = promo_tail(line);
        if line.is_empty() || reader_noise(line) {
            continue;
        }
        if blank {
            out.push("");
        }
        blank = false;
        out.push(line);
    }
    out.join("\n")
}

fn restored_reader(raw: &str, page_title: &str, domain: &str) -> String {
    let body = raw.strip_prefix(page_title).unwrap_or(raw);
    let lines = body.lines().take_while(|line| {
        domain != "twbook.cc"
            || ![
                "溫馨提示: 網站即將改版",
                "溫馨提示：網站即將改版",
                "温馨提示: 网站即将改版",
                "温馨提示：网站即将改版",
            ]
            .iter()
            .any(|marker| line.contains(marker))
    });
    let body = lines
        .filter(|line| {
            if domain == "greatlyname.com" {
                ![
                    "快眼看书",
                    "快眼看書",
                    "书友最值得收藏的网络小说阅读网",
                    "書友最值得收藏的網絡小說閱讀網",
                    "简体版 · 繁體版",
                    "简体版·繁體版",
                ]
                .iter()
                .any(|marker| trim(line).starts_with(marker))
            } else if domain == "qidiy.com" {
                let line = trim(line);
                !matches!(
                    line,
                    "（本章未完，请点击下一页继续阅读）" | "(本章未完，请点击下一页继续阅读)"
                )
            } else {
                true
            }
        })
        .collect::<Vec<_>>()
        .join("\n");
    common_reader(&body)
}

fn quanben_reader(raw: &str, page_title: &str) -> String {
    let body = raw.strip_prefix(page_title).unwrap_or(raw);
    let mut lines = Vec::new();
    for line in body.lines().map(trim).filter(|line| !line.is_empty()) {
        if !lines.is_empty()
            && [
                "回目录",
                "回目錄",
                "上一章",
                "下一章",
                "© 2010-",
                "全本小说网",
                "全本小說網",
            ]
            .iter()
            .any(|marker| line.starts_with(marker))
        {
            break;
        }
        lines.push(line);
    }
    lines.join("\n")
}

pub(super) fn page_title(raw: &str, domain: &str) -> String {
    if domain != "nana00.com" {
        return normalize(raw);
    }
    static PAGE: OnceLock<Regex> = OnceLock::new();
    let text = normalize(raw);
    trim(
        &PAGE
            .get_or_init(|| Regex::new(r"\s*[（(]\s*\d+\s*/\s*\d+\s*[）)]\s*$").unwrap())
            .replace(&text, ""),
    )
    .to_owned()
}

fn nana_reader(raw: &str, title: &str) -> String {
    let mut lines = Vec::new();
    for line in raw.lines().map(trim) {
        if [
            "热门推荐",
            "熱門推薦",
            "本站所有小说为转载作品",
            "本站所有小說為轉載作品",
            "@2023-2025 娜娜阅读网",
            "@2023-2025 娜娜閱讀網",
        ]
        .iter()
        .any(|marker| line.starts_with(marker))
        {
            break;
        }
        let line = page_title(line, "nana00.com");
        if line == title || line.is_empty() || reader_noise(&line) {
            continue;
        }
        if [
            "将本站设为首页",
            "將本站設為首頁",
            "收藏娜娜阅读网",
            "收藏娜娜閱讀網",
            "字:",
            "字：",
            "背景色:",
            "背景色：",
            "本章未完",
        ]
        .iter()
        .any(|marker| line.starts_with(marker))
        {
            continue;
        }
        lines.push(line);
    }
    lines.join("\n")
}

fn ttks_promo(line: &str) -> &str {
    let key = nfkc(line).replace(' ', "").to_lowercase();
    let site = ["天天看小說", "天天看小说", "ttks.tw", "ttk.tw"]
        .iter()
        .any(|s| key.contains(s));
    let promo = [
        "域名",
        "書庫",
        "书库",
        "本站",
        "收藏",
        "記住",
        "记住",
        "本書首發",
        "本书首发",
        "超順暢",
        "超顺畅",
    ]
    .iter()
    .any(|s| key.contains(s));
    if !(site && promo) {
        return line;
    }
    let cut = [
        "〖寫到這裡",
        "〖写到这里",
        "寫到這裡",
        "写到这里",
        "記住本站域名",
        "记住本站域名",
        "本書首發",
        "本书首发",
        "天天看小說",
        "天天看小说",
    ]
    .iter()
    .filter_map(|s| line.find(s))
    .min();
    if let Some(cut) = cut {
        return line[..cut].trim_end_matches([' ', '，', ',', '、', '；', ';', '：', ':', '〖']);
    }
    if line.chars().count() <= 160 {
        ""
    } else {
        line
    }
}

fn ttks_reader(raw: &str, title: &str) -> String {
    raw.lines()
        .map(trim)
        .filter(|line| *line != title && !reader_noise(line))
        .map(ttks_promo)
        .filter(|line| !line.is_empty())
        .collect::<Vec<_>>()
        .join("\n")
}

pub(super) fn finish(raw: &str, page_title: &str, title: &str, domain: &str) -> String {
    if domain == "m.xqishuta.net" {
        return super::toc::xq_clean_body(raw, title, page_title);
    }
    if domain == "nana00.com" {
        return nana_reader(raw, title);
    }
    if domain == "ttks.tw" {
        return ttks_reader(raw, page_title);
    }
    if domain == "quanben-xiaoshuo.com" {
        return quanben_reader(raw, page_title);
    }
    if matches!(
        domain,
        "twkan.com"
            | "twbook.cc"
            | "greatlyname.com"
            | "qidiy.com"
            | "ixdzs8.com"
            | "ixdzs.tw"
            | "timotxt.com"
    ) {
        return restored_reader(raw, page_title, domain);
    }
    let body = if page_title.is_empty() {
        raw
    } else {
        raw.strip_prefix(page_title).unwrap_or(raw)
    };
    let body = line_whitespace(&normalize(body));
    let body = strip_leading_title(&body, title);
    let body = deduplicate(&body);
    let body = clean_for_domain(domain, &body);
    line_whitespace(&common_reader(&body))
}

pub fn clean_for_domain(domain: &str, text: &str) -> String {
    let domain = trim(domain).to_lowercase();
    let host = domain
        .split("://")
        .last()
        .unwrap_or("")
        .split('/')
        .next()
        .unwrap_or("")
        .split(':')
        .next()
        .unwrap_or("")
        .trim_matches(|c| matches!(c, '.' | '/' | ' '));
    let host = host.strip_prefix("www.").unwrap_or(host);
    if host != "101kks.com" && !host.ends_with(".101kks.com") {
        return text.to_owned();
    }
    static PATTERNS: OnceLock<(Regex, Regex, Regex, Regex)> = OnceLock::new();
    let (date, author, both, tag) = PATTERNS.get_or_init(|| {
        (
            Regex::new(r"^\d{4}[-/.]\d{1,2}[-/.]\d{1,2}\s+\d{1,2}:\d{2}(?::\d{2})?$").unwrap(),
            Regex::new(r"^作者\s*[：:]\s*\S.*$").unwrap(),
            Regex::new(
                r"^\d{4}[-/.]\d{1,2}[-/.]\d{1,2}\s+\d{1,2}:\d{2}(?::\d{2})?\s+作者\s*[：:]\s*\S.*$",
            )
            .unwrap(),
            Regex::new(r"^[\p{L}\p{N}_\u{3400}-\u{9fff}\u{F900}-\u{FAFF}·・-]{1,12}$").unwrap(),
        )
    });
    let normalized = text.replace("\r\n", "\n").replace('\r', "\n");
    let lines = normalized.split('\n').collect::<Vec<_>>();
    let next = |start: usize| (start..lines.len()).find(|&i| !trim(lines[i]).is_empty());
    let Some(first) = next(0) else {
        return text.to_owned();
    };
    let mut cursor = if both.is_match(trim(lines[first])) {
        first + 1
    } else if date.is_match(trim(lines[first])) {
        let Some(a) = next(first + 1) else {
            return text.to_owned();
        };
        if !author.is_match(trim(lines[a])) {
            return text.to_owned();
        }
        a + 1
    } else {
        return text.to_owned();
    };
    for _ in 0..32 {
        let Some(i) = next(cursor) else {
            break;
        };
        let line = trim(lines[i]);
        if !tag.is_match(line)
            || line
                .chars()
                .any(|c| "。！？!?；;，,：:“”‘’（）()【】[]《》〈〉…～~".contains(c))
        {
            break;
        }
        cursor = i + 1;
    }
    trim(&lines[cursor..].join("\n")).to_owned()
}
