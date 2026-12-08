//! Direct port of quality/{core,structure,terminology,reporting,fingerprint}.py.
//! Local/project QC is diagnostic, not permission to publish or rewrite text.
use crate::{
    book_text::{lf, py_space, trim, Result},
    chapter_context::{field, list, sha, truthy},
    chapter_numbers::extract_chapter_number_smart,
    translation_unicode::casefold,
    txt_structure::lines,
};
use regex::Regex;
use serde_json::{json, Value};
use sha1::{Digest, Sha1};
use std::{
    collections::{BTreeMap, HashMap, HashSet},
    sync::OnceLock,
};
const AUTHOR: &str = r###"(?im)^\s*(?:[\(\[\{「『【《〈<""«\s\-–—_#*~|·•\u{2022}]*)(?:\b(?:П[\.\s]*С|P[\.\s]*S|П[\.\s]*П[\.\s]*С|P[\.\s]*P[\.\s]*S)\b(?:[\.\s]*\d+)?|(?:(?:От|Слово)\s+(?:автора|переводчика|переводчицы|редактора|редакции|беты|команды(?:\s+перевода)?))\b|(?:Автор|Переводче|Редактор)ск(?:ое|ая|ие|ого|ой)?\s+(?:примечани[ея]|заметк[аи]|послесловие|предисловие|отступление)\b|Примечани[ея]\s+(?:автора|переводчика|редактора)\b|(?:Авт|Пер|Ред)\.\s*прим\b|(?:Прим\.\s*(?:пер|перев|переводч|ред|редакц|корр)\.?|Примечани[ея]\s+(?:переводчик[а-я]*|перевода|редактор[а-я]*|редакции|корректор[а-я]*)|Комментарий\s+(?:переводчик[а-я]*|редактор[а-я]*|редакции|корректор[а-я]*))\s*[:：\-–—]\s*|(?:Переводчик|Переводчица|Редактор|Редакция|Корректор|Корректура|Перевод|Примечания)\s*[:：\-–—]\s*|(?:(?:пер|перев|перевод|переводчик|переводчица|ред|редакт|редактор|редакция|корр|корректор|бета|бета-?ридер|гамма|клин|клинер|тайп|тайпер|эдит|едит|tl|tr|trans|ed|pr|qc)\.?)\s*[:：\-–—]\s*|(?:Примечани[ея]|Коммент(?:арий|арии)?|Пояснени[ея]|Сноск[аи]|Оффтоп)\s*[:：\-–—]\s*|(?:От\s+себя|Вместо\s+(?:послесловия|предисловия)|(?:Предисловие|Послесловие)(?:\s+(?:автора|переводчика|редактора|редакции))?)\s*[:：\-–—]\s*|\bA\s*/\s*N\b|\b(?:Author|Translator|Editor)(?:'s)?\s+(?:Note|Thought)s?\b|\b(?:Translator|TL|ED)\s*Notes?\b|\bTL\b\s*[:：\-–—]\s*|\b(?:Afterword|Epilogue|Postscript)\b|\bNotes?\b\s*[:：]\s*|\bFootnotes?\b\s*[:：]?\s*|作者(?:有话说|有話說|的话|的話|说|說|留言|寄语|的话说|的話說)\s*[:：\-–—]?\s*|(?:译者|譯者)\s*(?:注|註|按)\s*[:：\-–—]?\s*|(?:作者|譯者|译者)\s*(?:注|註|按)\s*[:：\-–—]?\s*|(?:后|後)(?:记|記|话|話)\s*[:：\-–—]?\s*|附言\s*[:：\-–—]?\s*|(?:备注|備註|说明|說明)\s*[:：]\s*|注\s*[:：]\s*|\b[ＰP][．.\s]*[ＳS]\b(?:\s*[:：\-–—])?)"###;
const SPAM: &str = r###"(?i)\(От автора:[^)]{0,300}\)|прошу (вашей )?поддержки|подписка на книгу|добавьте (е[ёе] )?в библиотеку|голос(уйте|ами|ов)?\s+за\s+(меня|произведение|книгу)|рекомендательн[а-я]+\s+билет[а-я]*|корол[её]м\s+голосов|бонусная глава\s+(за|при)|прошу прощения за (задержку|опоздание)|жду\s+\d+\s+.{0,40}?билет[а-я]*|(?:power|stone)\s*votes?|please\s+(?:vote|support)|сандзян|чанмаосян|алмазн[а-я]+\s+(билет|голос)[а-я]*|\bф[еэ]йл[а-я]*|\bepic\s*fail\b|(?:подарите|кидайте|бросайте|жду)\s+(?:мне\s+)?цвет[ыоа-я]*|цветы\s+для\s+(?:автора|музы)|куплю\s+цветы|\bплатн(?:ый|ая|ое|ые)\s+режим\b|\bпереход(?:ит|им|ят)?\s+в\s+платн(?:ый|ая|ое|ые)\s+режим\b|\bпереход\s+на\s+платн(?:ый|ая|ое|ые)\s+режим\b|\bкнига\s+переход(?:ит)?\s+в\s+платн(?:ый|ая|ое|ые)\s+режим\b|\bподдерж(?:ите|ать|и)\b.{0,60}?\bподписк[а-я]*\b|\bоформ(?:ите|лять|ил|ила)\b.{0,60}?\bподписк[а-я]*\b|\bподпис(?:ывайт(?:есь|е)|аться|ка)\b.{0,60}?\bподдерж\b|\bподпиш(?:итесь|ись)\b|\bставь(?:те)?\s*(?:лайк|лайки)\b|\bлайк(?:и|ов)?\b|\bподел(?:итесь|ись)\b|\bрепост(?:ните|ни)?\b|\bподдерж(?:ите|и|ка)\s+книг[ауеы]\b|\bбонусн(?:ые|ая|ое)?\s+монет[а-я]*\b|\bмонет[а-я]*\s+за\s+просмотр\s+реклам[а-я]*\b|\bпросмотр\s+реклам[а-я]*\b|\bна\s+платформе\s+можно\b.{0,60}?\bреклам\b|\bголос(?:а|ов|уйте|уй|ами)\b.{0,60}?\bза\s+(?:книг[ауеы]|глав[ауеы]|меня|произведени[ея])\b|\b(?:vote|votes|voting)\b.{0,60}?\b(?:book|chapter|me|author)\b|\bбилет(?:ы|ов|ик|ики)\b.{0,60}?\b(?:за|для)\s+(?:книг[ауеы]|автора|глав[ауеы])\b|\bалмазн[а-я]+\s+билет[а-я]*\b|\bрекоменд(?:ательн[а-я]+)?\s+билет[а-я]*\b|\bподним(?:ите|ать)\s+в\s+топ\b|\bв\s+топ(?:ы|е|ах)?\b.{0,60}?\b(?:книг[ауеы]|глав[ауеы]|произведени[ея])\b|\bрейтинг(?:а|е|и)?\b.{0,60}?\b(?:книг[ауеы]|глав[ауеы]|произведени[ея])\b|\bстатистик(?:а|у|е)\b.{0,60}?\b(?:поддерж|подписк|голос|билет|донат)\b|\bвозможн[а-я]*\s+(?:небольш[а-я]*\s+)?задержк[а-я]*\b|\bвылож[ауеы]?\s+(?:позже|завтра|сегодня)\b|\bобновлени[ея]\s+будет\s+(?:позже|завтра|сегодня)\b|\bвылож[ауеы]?\s+\d+\s+глав[а-я]*\b|\b(?:пять|шесть|семь|восемь|девять|десять)\s+глав\b|\bвыложу\s+либо\b|\bобъединю\s+их\s+в\s+одну\b|благодарю за пожертвования|спасибо за донат|спасибо за поддержку|спасибо пользовател[яей]|donation[s]?|thanks? for (the )?donation|благодарю пользователей|\bдонат(?:ы|ов|ить)?\b|\bпожертвовани[ея]\b|\bподдерж(?:ка|ите|ать)\b.{0,60}?\bруб(?:лей)?\b|\b(?:сбер|тинькофф|юмани|yoomoney|qiwi|boosty|patreon)\b|состояние сегодня|на душе неспокойно|ужасно подавлен|пишу и .{0,60}? отвлекаюсь|замираю перед монитором|закрываю лицо руками|сегодня только \d+ глав|сегодня всего \d+ глав|\bраздел\s+комментариев\b|\bя\s+читаю\s+их\s+все\b|\bесли\s+я\s+не\s+отвечаю\b|\bчитател(?:и|ям|ях)\b"###;
const LLM: &str = r###"(?i)\b(?:как|являясь)\s+(?:искусственн|больш(?:ой|ая)|языков(?:ой|ая))\s+(?:интеллект|модель)|\b(?:as|i\s+am)\s+(?:an|a)\s+(?:ai|language\s+model)|作为(?:一个)?(?:人工智能|语言模型)|\bне\s+могу\s+(?:помочь|выполнить|предоставить|создать|генерировать|написать)|\bя\s+не\s+(?:имею|могу)\s+доступа|\bнарушает\s+(?:политику|правила)\s+безопасности|\bк\s+сожалению,\s+я\s+не\s+могу|\bизвините,\s+но\s+я\s+не|\b(?:i|I)\s+(?:can't|cannot|am\s+unable\s+to)\s+(?:fulfill|generate|provide|assist|do\s+that)|\b(?:violate|against)\s+(?:safety|content)\s+policy|\bsorry,\s+but\s+I\s+(?:can't|cannot)|\bapologize,\s+but|\bпримечание\s+переводчика|\bудалено\s+в\s+соответствии\s+с|\btranslator's\s+note|\b\[\s*(?:note|translation|примечание)|\bвот\s+(?:перевод|текст|история|глава),?\s+котор(?:ый|ую|ое)\s+вы\s+просили|\bhere\s+is\s+the\s+(?:translation|text|chapter)"###;
const SITE: &str = r###"(?i)(?:след(?:ующ|ующая)|пред(?:ыдущ|ыдущая))\s+глав[ауеы]|\b(?:next|previous|prev)\s+chapter\b|\bчитать\s+(?:дальше|на\s+сайте|полную\s+версию)\b|\b(?:содержание|оглавление)\s+(?:глав|тома)\b|\b(?:table\s+of\s+contents|toc)\b|(?:подписат(?:ься|есь)|подписка)\s+(?:на|в|к)\b|\b(?:leave\s+a\s+comment|add\s+to\s+library)\b|\b(?:поставьте|ставь|не\s+забудьте)\s+(?:лайк|оценку|рейтинг)\b|\b(?:rate\s+this|bookmark\s+this)\b|\b(?:уведомления\s+о\s+новых|новые\s+главы\s+в)\b|\b(?:patreon|boosty|ko-fi|paypal|donate|donatello)\b|\b(?:telegram|discord|vk\.com|t\.me|группа\s+вк)\b|\b(?:спонсор(?:ы)?|меценат(?:ы)?)\s+главы\b|\b(?:источник\s+перевода|оригинал(?:\s+текста)?)\b|\b(?:перевод\s+выполнен|переведено\s+для|команда\s+перевода)\b|\b(?:translation\s+by|translated\s+by)\b|^(?:tl|ed|pr|qc|raw|trans):\s|\b(?:найд(?:ена|ете|ешь)\s+ошибк[уи]|сообщить\s+об\s+ошибке)\b|\b(?:report\s+(?:an\s+)?error|typo)\b|\bпубличная\s+бета\b"###;
const RECAP: &str = r###"(?is)\b(в\s+главе\s+\d+\b|кратк(?:ое|ий)\s+содержан(?:ие|ия)\b|кратк(?:ий|ое)\s+пересказ\b|желаете\s+ли\s+вы\s+узнать\b|хотите\s+узнать\b|в\s+следующ(?:ей|ую)\s+главе\b)"###;
const CTA: &str = r###"(?is)\b(желаете\s+ли\s+вы\s+узнать|хотите\s+узнать|узнать\s+кратк(?:ое|ий)\s+содержан)\b.*\?"###;

fn re(p: &str) -> Regex {
    Regex::new(p).expect("original QC regex")
}
struct Rules {
    author: Regex,
    author_heading: Regex,
    spam: Regex,
    llm: Regex,
    site: Regex,
    recap: Regex,
    cta: Regex,
    chapter_ref: Regex,
    han: Regex,
    en: Regex,
    bad: Vec<Regex>,
    leftovers: Vec<Regex>,
    paragraph: Regex,
    spaces: Regex,
    ws: Regex,
    linebreak: Regex,
}
fn rules() -> &'static Rules {
    static R: OnceLock<Rules> = OnceLock::new();
    R.get_or_init(|| Rules {
        author: re(AUTHOR),
        author_heading: re(r"(?i)^(?:Глава|Chapter|Том|Vol|Part|Book|№)\s*\d+"),
        spam: re(SPAM),
        llm: re(LLM),
        site: re(SITE),
        recap: re(RECAP),
        cta: re(CTA),
        chapter_ref: re(r"(?is)\bв\s+главе\s+(\d+)\b"),
        han: re(r"[\u{4e00}-\u{9fff}\u{3400}-\u{4dbf}\u{f900}-\u{faff}]"),
        en: re(r"[a-zA-Z]{5,}"),
        bad: [r"(?s)<<<.*?>>>", r"@@+", r"(?s)\[\[.*?\]\]"]
            .iter()
            .map(|p| re(p))
            .collect(),
        leftovers: [
            r"(?is)<\s*/?\s*[a-z][a-z0-9:_-]*[^>]*>",
            r"(?is)&(?:nbsp|amp|lt|gt|quot|apos|#\d+|#[xX][0-9a-fA-F]+);",
            r"(?m)(\*\*|__|\x60\x60\x60|~~~)",
            r"⟦[^⟧]{1,40}⟧",
        ]
        .iter()
        .map(|p| re(p))
        .collect(),
        paragraph: re(r"\n\s*\n"),
        spaces: re(r"[ \t\u{a0}]+"),
        ws: re(r"\s+"),
        linebreak: re(r"[\n\r\x0b\x0c\x1c-\x1e\u{85}\u{2028}\u{2029}]"),
    })
}
fn cp(s: &str) -> usize {
    s.chars().count()
}
fn prefix(s: &str, n: usize) -> String {
    s.chars().take(n).collect()
}
fn norm_ws(s: &str) -> String {
    trim(s)
        .split(py_space)
        .filter(|x| !x.is_empty())
        .collect::<Vec<_>>()
        .join(" ")
}
fn round(v: f64, n: i32) -> f64 {
    let f = 10f64.powi(n);
    (v * f).round_ties_even() / f
}
fn sig(s: &str) -> String {
    format!("{:x}", Sha1::digest(norm_ws(&s.to_lowercase()).as_bytes()))
}
fn severity(flags: &[Value], issues: &[Value]) -> &'static str {
    let critical = |v: &Value| {
        matches!(
            v.as_str(),
            Some("empty_body" | "too_short" | "duplicate_body" | "llm_meta_leak" | "cn")
        )
    };
    if flags.iter().any(critical) || issues.iter().any(|i| critical(&i["key"])) {
        "error"
    } else if flags.is_empty() && issues.is_empty() {
        "ok"
    } else {
        "warn"
    }
}
#[derive(Default)]
struct Report {
    flags: Vec<Value>,
    issues: Vec<Value>,
    metrics: serde_json::Map<String, Value>,
}
impl Report {
    fn add(&mut self, flag: &str, key: &str, hit: &str, pos: Option<usize>, extra: Value) {
        if !self.flags.iter().any(|f| f == flag) {
            self.flags.push(json!(flag));
        }
        let mut v = json!({"key":key});
        if !hit.is_empty() {
            v["hit"] = json!(hit);
        }
        if let Some(p) = pos {
            v["pos"] = json!(p);
        }
        if let Some(m) = extra.as_object() {
            v.as_object_mut().unwrap().extend(m.clone());
        }
        self.issues.push(v);
    }
    fn put(&mut self, k: &str, v: Value) {
        self.metrics.insert(k.to_owned(), v);
    }
    fn patch(self) -> Value {
        json!({"flags":self.flags,"issues":self.issues,"metrics":self.metrics})
    }
}
fn pos(s: &str, b: usize) -> usize {
    cp(&s[..b])
}
fn issue(r: &mut Report, k: &str, hit: &str, p: Option<usize>) {
    r.add(k, k, hit, p, Value::Null);
}
fn n(v: &Value, k: &str) -> i64 {
    v[k].as_i64().unwrap_or(0)
}
fn chapter_no(s: &str) -> Result<Option<i64>> {
    Ok(extract_chapter_number_smart(s)?)
}
pub fn chapter(ch: &Value) -> Result<Value> {
    let title = field(ch, "title");
    let body = field(ch, "body");
    let number = n(ch, "chapter_no");
    let b = trim(&body);
    let r = rules();
    let mut out = Report::default();
    out.put("body_len", json!(cp(&body)));
    out.put(
        "line_count",
        json!(if body.is_empty() {
            0
        } else {
            body.matches('\n').count() + 1
        }),
    );
    out.put("chapter_no", json!(number));
    if b.is_empty() {
        issue(&mut out, "empty_body", "Пустой текст главы", Some(0));
    } else if cp(b) < 150 {
        out.add(
            "too_short",
            "too_short",
            &format!("Слишком короткая глава: {}", cp(b)),
            Some(0),
            json!({"length":cp(b)}),
        );
    }
    if let Some(m) = r.han.find(b) {
        issue(
            &mut out,
            "cn",
            "Найден китайский текст",
            Some(pos(b, m.start())),
        );
    }
    if let Some(m) = r.en.find(b) {
        issue(
            &mut out,
            "en",
            "Найден английский текст",
            Some(pos(b, m.start())),
        );
    }
    let unified = lf(&body);
    // Python splitlines(True): positions refer to the LF-normalized chapter.
    let mut raw_lines = Vec::new();
    let mut start = 0;
    for m in r.linebreak.find_iter(&unified) {
        raw_lines.push((start, &unified[start..m.end()]));
        start = m.end();
    }
    if start < unified.len() {
        raw_lines.push((start, &unified[start..]));
    }
    let nonempty = raw_lines
        .iter()
        .filter(|(_, l)| !trim(l).is_empty())
        .collect::<Vec<_>>();
    let count = nonempty.len();
    let edge = (round(count as f64 * 0.20, 0) as usize).clamp(10, 80);
    let mut found = 0;
    for (i, (start, l)) in nonempty.iter().enumerate() {
        if edge * 2 < count && i >= edge && i < count - edge {
            continue;
        }
        let l = trim(l);
        if cp(l) >= 500 {
            continue;
        }
        if (!r.author_heading.is_match(l) && r.author.is_match(l)) || r.spam.is_match(l) {
            out.add(
                "ps",
                "author_note",
                &prefix(l, 200),
                Some(pos(&unified, *start)),
                Value::Null,
            );
            found += 1;
            if found == 5 {
                break;
            }
        }
    }
    let ls = unified
        .split('\n')
        .map(trim)
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>();
    if !ls.is_empty() {
        let sample = if ls.len() <= 70 {
            ls.clone()
        } else {
            ls[..30]
                .iter()
                .chain(&ls[ls.len() - 40..])
                .copied()
                .collect()
        };
        let hits = sample
            .iter()
            .filter(|l| cp(l) <= 250 && r.site.is_match(l))
            .take(10)
            .map(|l| prefix(l, 100))
            .collect::<Vec<_>>();
        out.put("site_garbage_sample_size", json!(sample.len()));
        if !hits.is_empty() {
            out.put("site_garbage_count", json!(hits.len()));
            for h in hits {
                issue(&mut out, "site_garbage", &h, None);
            }
        }
    }
    let recap_body = unified.replace('\u{a0}', " ");
    let mut best = None;
    let mut best_score = 0;
    for (i, para) in r
        .paragraph
        .split(&recap_body)
        .map(trim)
        .filter(|p| !p.is_empty())
        .enumerate()
    {
        let reference = r
            .chapter_ref
            .captures(para)
            .and_then(|m| m[1].parse::<i64>().ok());
        let score = 2 * i64::from(r.recap.is_match(para))
            + 3 * i64::from(r.cta.is_match(para))
            + 2 * i64::from(reference.is_some())
            + i64::from(cp(para) >= 280);
        if score > best_score {
            best_score = score;
            best = Some((i, reference, para));
        }
    }
    if best_score >= 4 {
        if let Some((i, reference, para)) = best {
            out.add(
                "recap_insert",
                "recap_insert",
                trim(&prefix(&norm_ws(para), 240)),
                None,
                json!({"score":best_score,"para_idx":i,"chapter_ref":reference}),
            );
            out.put("recap_score", json!(best_score));
            out.put("recap_para_idx", json!(i));
        }
    }
    let paras = r.paragraph.split(&unified).collect::<Vec<_>>();
    let clean = paras
        .iter()
        .map(|s| trim(&r.spaces.replace_all(s, " ")).to_owned())
        .collect::<Vec<_>>();
    let max_len = clean.iter().map(|s| cp(s)).max().unwrap_or(0);
    let max_lines = clean
        .iter()
        .position(|s| cp(s) == max_len)
        .map(|i| paras[i].matches('\n').count())
        .unwrap_or(0);
    let short = ls
        .iter()
        .filter(|s| cp(trim(&r.spaces.replace_all(s, " "))) <= 25)
        .count();
    let share = short as f64 / ls.len().max(1) as f64;
    if max_len >= 12000 && max_lines <= 5 {
        issue(
            &mut out,
            "too_long_paragraph",
            &format!("Плоский абзац: {max_len} символов"),
            None,
        );
    }
    if ls.len() >= 12 && share >= 0.55 {
        issue(
            &mut out,
            "too_many_short_lines",
            &format!("Коротких строк: {short}/{}", ls.len()),
            None,
        );
    }
    for (k, v) in [
        ("max_para_len", json!(max_len)),
        ("max_para_newlines", json!(max_lines)),
        (
            "paras_total",
            json!(clean.iter().filter(|s| !s.is_empty()).count()),
        ),
        ("lines_total", json!(ls.len())),
        ("short_lines", json!(short)),
        ("short_lines_share", json!(share)),
    ] {
        out.put(k, v);
    }
    let mut clean_title = trim(trim(&title).trim_start_matches('#')).to_owned();
    if clean_title.contains("⟦TSPLIT⟧") {
        clean_title = norm_ws(&clean_title.replace("⟦TSPLIT⟧", " "));
        issue(
            &mut out,
            "title_split",
            "Заголовок содержит служебный split-маркер",
            None,
        );
    }
    if let Some(tn) = chapter_no(&clean_title)? {
        let lines = lines(&body)
            .into_iter()
            .map(trim)
            .filter(|s| !s.is_empty())
            .collect::<Vec<_>>();
        let mut head = None;
        for l in lines.iter().take(12) {
            if let Some(n) = chapter_no(l)? {
                head = Some(n);
                break;
            }
        }
        if head == Some(tn) && !lines.is_empty() && chapter_no(lines[0])? == Some(tn) {
            issue(
                &mut out,
                "dup_header_in_body",
                &format!("Номер главы {tn} повторён в начале тела"),
                None,
            );
        }
        if let Some(h) = head.filter(|n| *n != tn) {
            issue(
                &mut out,
                "title_num_mismatch",
                &format!("Заголовок={tn}, начало тела={h}"),
                None,
            );
        }
    }
    for pat in &r.bad {
        if let Some(m) = pat.find(&body) {
            issue(
                &mut out,
                "bad_marker",
                &prefix(m.as_str(), 200),
                Some(pos(&body, m.start())),
            );
        }
    }
    for (i, (key, metric, threshold)) in [
        ("html_leftovers", "html_tag_count", 2),
        ("html_entity", "html_entity_count", 2),
        ("md_leftovers", "md_marker_count", 2),
        ("internal_mark", "internal_mark_count", 1),
    ]
    .iter()
    .enumerate()
    {
        let hits = r.leftovers[i].find_iter(&body).collect::<Vec<_>>();
        if hits.len() >= *threshold {
            issue(&mut out, key, &prefix(hits[0].as_str(), 200), None);
            out.put(metric, json!(hits.len()));
        }
    }
    for para in r.paragraph.split(&body) {
        if let Some(m) = r.llm.find(para) {
            let hit = prefix(&norm_ws(para), 200);
            let start = body
                .find(&prefix(para, 50))
                .map(|i| pos(&body, i) + pos(para, m.start()));
            issue(&mut out, "llm_meta_leak", &hit, start);
            break;
        }
    }
    let len = cp(b);
    if len >= 1800 {
        let marks = b
            .chars()
            .filter(|c| matches!(c, '.' | '!' | '?' | '…' | '。' | '！' | '？'))
            .count();
        let ratio = marks as f64 / len as f64;
        let threshold = 1.0 / 300.0;
        if marks <= 6 || ratio < threshold {
            issue(
                &mut out,
                "overcompress",
                &format!("len={len}, marks={marks}"),
                None,
            );
            out.put("sent_marks", json!(marks));
            out.put("mark_per_char", json!(round(ratio, 6)));
            out.put("overcompress_threshold", json!(round(threshold, 6)));
        }
    }
    let mut freq = HashMap::<String, (usize, usize)>::new();
    let mut count = 0usize;
    for l in &ls {
        let n = cp(l);
        if n < 12 || l.chars().filter(|c| c.is_alphanumeric()).count() <= n / 10 {
            continue;
        }
        let key = norm_ws(l);
        let v = freq.entry(key).or_insert((0, count));
        v.0 += 1;
        count += 1;
    }
    let threshold = (round(count as f64 * 0.01, 0) as usize).max(3);
    let mut common = freq.into_iter().collect::<Vec<_>>();
    common.sort_by_key(|(_, (n, order))| (std::cmp::Reverse(*n), *order));
    let common = common
        .into_iter()
        .take(10)
        .filter(|(_, (n, _))| *n >= threshold)
        .collect::<Vec<_>>();
    if let Some((top, (cnt, _))) = common.first() {
        issue(
            &mut out,
            "boilerplate_intra",
            &format!("Повторы строк в главе: top='{}' (x{cnt})", prefix(top, 140)),
            None,
        );
        out.put("intra_bp_lines", json!(common.len()));
        out.put(
            "intra_bp_total_repeats",
            json!(common.iter().map(|(_, (n, _))| n).sum::<usize>()),
        );
        out.put("intra_bp_top_count", json!(cnt));
    }
    if let Some(tn) = chapter_no(&title)?.filter(|t| number > 0 && *t != number) {
        out.add(
            "title_num_mismatch",
            "title_num_mismatch",
            &format!("Заголовок={tn}, chapter_no={number}"),
            None,
            json!({"title_num":tn,"chapter_no":number}),
        );
    }
    let severity = severity(&out.flags, &out.issues);
    Ok(
        json!({"flags":out.flags,"issues":out.issues,"metrics":out.metrics,"severity":severity,"len":cp(&body),"body_sig":sig(&body),"title_sig":sig(&title)}),
    )
}
fn bucket(result: &mut BTreeMap<i64, Report>, id: i64) -> &mut Report {
    result.entry(id).or_default()
}
fn numbering(chapters: &[Value], result: &mut BTreeMap<i64, Report>) {
    let rows = chapters
        .iter()
        .map(|c| (n(c, "id"), n(c, "chapter_no")))
        .filter(|(id, no)| *id > 0 && *no > 0)
        .collect::<Vec<_>>();
    let mut seen = HashSet::new();
    for &(id, no) in &rows {
        if !seen.insert(no) {
            issue(
                bucket(result, id),
                "duplicate_num",
                &format!("Дубликат номера: {no}"),
                None,
            );
        }
    }
    for pair in rows.windows(2) {
        let (_, prev) = pair[0];
        let (id, no) = pair[1];
        let key = if no < prev {
            "jump_back"
        } else if no > prev.saturating_add(1) {
            "gap"
        } else {
            continue;
        };
        issue(bucket(result, id), key, &format!("{prev} → {no}"), None);
    }
}
fn patches(r: BTreeMap<i64, Report>) -> Value {
    Value::Object(
        r.into_iter()
            .map(|(k, v)| (k.to_string(), v.patch()))
            .collect(),
    )
}
pub fn numbering_fast(chapters: &[Value]) -> Value {
    let mut result = BTreeMap::new();
    numbering(chapters, &mut result);
    patches(result)
}
fn duplicates(
    rows: impl Iterator<Item = (i64, String)>,
    result: &mut BTreeMap<i64, Report>,
    key: &str,
    hit: &str,
) {
    let mut groups = Vec::<Vec<i64>>::new();
    let mut index = HashMap::new();
    for (id, s) in rows {
        if s.is_empty() {
            continue;
        }
        let k = *index.entry(s).or_insert_with(|| {
            groups.push(Vec::new());
            groups.len() - 1
        });
        groups[k].push(id);
    }
    for g in groups.into_iter().filter(|g| g.len() > 1) {
        for id in g {
            issue(bucket(result, id), key, hit, None);
        }
    }
}
pub fn structure(chapters: &[Value]) -> Value {
    let mut result = BTreeMap::new();
    numbering(chapters, &mut result);
    duplicates(
        chapters
            .iter()
            .filter(|c| n(c, "id") > 0)
            .map(|c| (n(c, "id"), sig(&field(c, "title")))),
        &mut result,
        "duplicate_title",
        "Р”СѓР±Р»РёСЂСѓСЋС‰РёР№СЃСЏ Р·Р°РіРѕР»РѕРІРѕРє",
    );
    patches(result)
}
struct Prepared {
    id: i64,
    body: String,
    len: i64,
    title_sig: String,
    body_sig: String,
}
fn cached_string(v: &Value, k: &str, fallback: impl FnOnce() -> String) -> String {
    if truthy(&v[k]) {
        field(v, k)
    } else {
        fallback()
    }
}
pub fn project(chapters: &[Value], cached: &Value) -> Value {
    let rows = chapters
        .iter()
        .filter(|c| n(c, "id") > 0)
        .map(|c| {
            let id = n(c, "id");
            let body = field(c, "body");
            let cache = &cached[id.to_string()];
            let length = n(cache, "len");
            let len = if length == 0 {
                cp(&body) as i64
            } else {
                length
            };
            let body_sig = cached_string(cache, "body_sig", || sig(&body));
            let title_sig = cached_string(cache, "title_sig", || sig(&field(c, "title")));
            Prepared {
                id,
                body,
                len,
                title_sig,
                body_sig,
            }
        })
        .collect::<Vec<_>>();
    let mut result = BTreeMap::new();
    let mut lengths = rows
        .iter()
        .filter(|x| x.len > 0)
        .map(|x| x.len as f64)
        .collect::<Vec<_>>();
    lengths.sort_by(f64::total_cmp);
    if lengths.len() >= 6 {
        let q = |p: f64| {
            let v = (lengths.len() - 1) as f64 * p;
            let lo = v as usize;
            let hi = (lo + 1).min(lengths.len() - 1);
            let f = v - lo as f64;
            lengths[lo] * (1.0 - f) + lengths[hi] * f
        };
        let (q1, q3) = (q(0.25), q(0.75));
        let spread = (q3 - q1).max(1.0);
        let (lo, hi) = (q1 - 1.5 * spread, q3 + 1.5 * spread);
        let median = q(0.5);
        for row in &rows {
            let l = row.len as f64;
            if l <= 0.0 || !(l < lo || l > hi) || median <= 0.0 {
                continue;
            }
            let ratio = l / median;
            if !(ratio < 0.35 || ratio > 2.8) {
                continue;
            }
            let metrics = json!({"chapter_len":row.len,"median_len":round(median,2),"ratio_to_median":round(ratio,3),"iqr_lo":round(lo,2),"iqr_hi":round(hi,2)});
            let b = bucket(&mut result, row.id);
            b.add(
                "len_outlier",
                "len_outlier",
                &format!("Аномальная длина главы: {} симв.", row.len),
                None,
                metrics.clone(),
            );
            b.metrics.extend(metrics.as_object().unwrap().clone());
        }
    }
    numbering(chapters, &mut result);
    duplicates(
        rows.iter().map(|r| (r.id, r.title_sig.clone())),
        &mut result,
        "duplicate_title",
        "Дублирующийся заголовок",
    );
    duplicates(
        rows.iter()
            .filter(|r| !trim(&r.body).is_empty())
            .map(|r| (r.id, r.body_sig.clone())),
        &mut result,
        "duplicate_body",
        "Дублирующийся текст",
    );
    let mut freq = HashMap::<String, usize>::new();
    let mut local = HashMap::new();
    for r in &rows {
        let lines = lf(&r.body)
            .split('\n')
            .map(|l| casefold(&norm_ws(&l.replace('\u{a0}', " "))))
            .filter(|l| (25..=220).contains(&cp(l)))
            .collect::<HashSet<_>>();
        for l in &lines {
            *freq.entry(l.clone()).or_default() += 1;
        }
        local.insert(r.id, lines);
    }
    if !rows.is_empty() {
        let threshold = (round(rows.len() as f64 * 0.30, 0) as usize).max(2);
        // Original Counter fed from sets has nondeterministic ties at the top
        // 50/200 cutoff. Stable lexical ties are explicit for reproducibility.
        let mut ranked = freq
            .iter()
            .filter(|(_, n)| **n >= threshold)
            .collect::<Vec<_>>();
        ranked.sort_by(|(a, an), (b, bn)| bn.cmp(an).then(a.cmp(b)));
        let hot = ranked
            .into_iter()
            .take(50)
            .map(|(l, _)| l)
            .collect::<HashSet<_>>();
        for r in &rows {
            let mut hits = local[&r.id]
                .iter()
                .filter(|l| hot.contains(l))
                .cloned()
                .collect::<Vec<_>>();
            hits.sort_by(|a, b| freq[b].cmp(&freq[a]).then(a.cmp(b)));
            if hits.is_empty() {
                continue;
            }
            let total = hits.len();
            hits.truncate(10);
            let primary = hits[0].clone();
            let b = bucket(&mut result, r.id);
            b.add("global_boilerplate","global_boilerplate",&primary,None,json!({"chapters":freq[&primary],"share":round(freq[&primary] as f64/rows.len() as f64,4),"threshold":threshold,"hits":hits}));
            b.put("global_boilerplate_hits", json!(hits));
            b.put("global_boilerplate_count", json!(total));
        }
    }
    patches(result)
}
fn merge_maps(a: &Value, b: &Value) -> Value {
    let mut m = a.as_object().cloned().unwrap_or_default();
    m.extend(b.as_object().cloned().unwrap_or_default());
    Value::Object(m)
}
fn uniq_flags(flags: impl Iterator<Item = Value>) -> Vec<Value> {
    let mut seen = HashSet::new();
    flags
        .filter(|v| {
            !trim(&crate::chapter_context::string(v)).is_empty() && seen.insert(v.to_string())
        })
        .collect()
}
pub fn merge_structure(old: &Value, patch: &Value) -> Value {
    let structural = |v: &Value| {
        matches!(
            v.as_str(),
            Some("duplicate_num" | "gap" | "jump_back" | "duplicate_title")
        )
    };
    let issues = list(&old["issues"])
        .iter()
        .filter(|v| v.is_object() && !structural(&v["key"]))
        .chain(list(&patch["issues"]).iter().filter(|v| v.is_object()))
        .cloned()
        .collect::<Vec<_>>();
    let flags = uniq_flags(
        list(&old["flags"])
            .iter()
            .filter(|v| !structural(v))
            .chain(list(&patch["flags"]))
            .cloned(),
    );
    let mut out = if old.is_object() {
        old.clone()
    } else {
        json!({})
    };
    out["severity"] = json!(severity(&flags, &issues));
    out["flags"] = json!(flags);
    out["issues"] = json!(issues);
    out["metrics"] = merge_maps(&old["metrics"], &patch["metrics"]);
    out
}
pub fn merge(local: &Value, patch: &Value) -> Value {
    let mut seen = HashSet::new();
    let issues = list(&local["issues"])
        .iter()
        .chain(list(&patch["issues"]))
        .filter(|i| i.is_object() && seen.insert(json!([i["key"], i["hit"], i["pos"]]).to_string()))
        .cloned()
        .collect::<Vec<_>>();
    let flags = uniq_flags(
        list(&local["flags"])
            .iter()
            .chain(list(&patch["flags"]))
            .cloned(),
    );
    json!({"severity":severity(&flags,&issues),"flags":flags,"issues":issues,"metrics":merge_maps(&local["metrics"],&patch["metrics"]),"len":n(local,"len"),"body_sig":field(local,"body_sig"),"title_sig":field(local,"title_sig")})
}
pub fn run_project(chapters: &[Value], stale: Option<&[Value]>, cached: &Value) -> Result<Value> {
    let mut locals = json!({});
    let stale = stale.map(|s| s.iter().filter_map(Value::as_i64).collect::<HashSet<_>>());
    for c in chapters {
        let id = n(c, "id");
        if id <= 0 {
            continue;
        }
        let k = id.to_string();
        let old = &cached[&k];
        locals[&k] = if stale.as_ref().is_some_and(|s| !s.contains(&id)) && old.is_object() {
            old.clone()
        } else {
            chapter(c)?
        };
    }
    let patches = project(chapters, &locals);
    let mut out = json!({});
    for c in chapters {
        let id = n(c, "id");
        if id > 0 {
            let k = id.to_string();
            out[&k] = merge(&locals[&k], &patches[&k]);
        }
    }
    Ok(out)
}
pub fn glossary_revision(glossary: &[Value]) -> String {
    let mut rows = glossary
        .iter()
        .filter(|v| v.is_object())
        .map(
            |v| json!({"original":field(v,"original"),"rus":field(v,"rus"),"note":field(v,"note")}),
        )
        .collect::<Vec<_>>();
    rows.sort_by_cached_key(|v| {
        [
            casefold(&field(v, "original")),
            casefold(&field(v, "rus")),
            casefold(&field(v, "note")),
        ]
    });
    sha(&json!(rows).to_string())
}
pub fn fingerprint(text: &str, glossary_hash: &str, version: i64) -> Value {
    json!({"translation_hash":sha(text),"glossary_revision":glossary_hash,"qc_version":version})
}
pub fn current(qc: &Value, fingerprint: &Value) -> bool {
    let saved = &qc["_fingerprint"];
    saved.is_object()
        && fingerprint
            .as_object()
            .is_some_and(|m| m.iter().all(|(k, v)| saved.get(k) == Some(v)))
}
pub fn attach(qc: &Value, fp: &Value) -> Value {
    let mut out = if qc.is_object() {
        qc.clone()
    } else {
        json!({})
    };
    out["_fingerprint"] = fp.clone();
    out
}
