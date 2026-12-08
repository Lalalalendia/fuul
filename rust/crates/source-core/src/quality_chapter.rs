//! Original per-chapter checks in their historical diagnostic order.
use crate::{
    book_text::{lf, trim, Result},
    chapter_context::field,
    chapter_numbers::extract_chapter_number_smart,
    quality_common::{cp, issue, n, norm_ws, pos, prefix, round, severity, sig, Report},
    txt_structure::lines,
};
use regex::Regex;
use serde_json::{json, Value};
use std::{collections::HashMap, sync::OnceLock};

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
    check_basic(b, r, &mut out);
    let unified = lf(&body);
    check_author_notes(&unified, r, &mut out);
    let ls = unified
        .split('\n')
        .map(trim)
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>();
    check_site_garbage(&ls, r, &mut out);
    check_recap(&unified, r, &mut out);
    check_paragraphs(&unified, &ls, r, &mut out);
    check_heading(&title, &body, &mut out)?;
    check_markup(&body, r, &mut out);
    check_overcompression(b, &mut out);
    check_repeated_lines(&ls, &mut out);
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

fn check_basic(b: &str, r: &Rules, out: &mut Report) {
    if b.is_empty() {
        issue(out, "empty_body", "Пустой текст главы", Some(0));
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
            out,
            "cn",
            "Найден китайский текст",
            Some(pos(b, m.start())),
        );
    }
    if let Some(m) = r.en.find(b) {
        issue(
            out,
            "en",
            "Найден английский текст",
            Some(pos(b, m.start())),
        );
    }
}

fn check_author_notes(unified: &str, r: &Rules, out: &mut Report) {
    // Python splitlines(True): positions refer to the LF-normalized chapter.
    let mut raw_lines = Vec::new();
    let mut start = 0;
    for m in r.linebreak.find_iter(unified) {
        raw_lines.push((start, unified[start..m.end()]));
        start = m.end();
    }
    if start < unified.len() {
        raw_lines.push((start, unified[start..]));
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
                Some(pos(unified, *start)),
                Value::Null,
            );
            found += 1;
            if found == 5 {
                break;
            }
        }
    }
}

fn check_site_garbage(ls: &[&str], r: &Rules, out: &mut Report) {
    if !ls.is_empty() {
        let sample = if ls.len() <= 70 {
            ls.to_vec()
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
                issue(out, "site_garbage", &h, None);
            }
        }
    }
}

fn check_recap(unified: &str, r: &Rules, out: &mut Report) {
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
}

fn check_paragraphs(unified: &str, ls: &[&str], r: &Rules, out: &mut Report) {
    let paras = r.paragraph.split(unified).collect::<Vec<_>>();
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
            out,
            "too_long_paragraph",
            &format!("Плоский абзац: {max_len} символов"),
            None,
        );
    }
    if ls.len() >= 12 && share >= 0.55 {
        issue(
            out,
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
}

fn check_heading(title: &str, body: &str, out: &mut Report) -> Result<()> {
    let mut clean_title = trim(trim(title).trim_start_matches('#')).to_owned();
    if clean_title.contains("⟦TSPLIT⟧") {
        clean_title = norm_ws(&clean_title.replace("⟦TSPLIT⟧", " "));
        issue(
            out,
            "title_split",
            "Заголовок содержит служебный split-маркер",
            None,
        );
    }
    if let Some(tn) = chapter_no(&clean_title)? {
        let lines = lines(body)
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
                out,
                "dup_header_in_body",
                &format!("Номер главы {tn} повторён в начале тела"),
                None,
            );
        }
        if let Some(h) = head.filter(|n| *n != tn) {
            issue(
                out,
                "title_num_mismatch",
                &format!("Заголовок={tn}, начало тела={h}"),
                None,
            );
        }
    }
    Ok(())
}

fn check_markup(body: &str, r: &Rules, out: &mut Report) {
    for pat in &r.bad {
        if let Some(m) = pat.find(body) {
            issue(
                out,
                "bad_marker",
                &prefix(m.as_str(), 200),
                Some(pos(body, m.start())),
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
        let hits = r.leftovers[i].find_iter(body).collect::<Vec<_>>();
        if hits.len() >= *threshold {
            issue(out, key, &prefix(hits[0].as_str(), 200), None);
            out.put(metric, json!(hits.len()));
        }
    }
    for para in r.paragraph.split(body) {
        if let Some(m) = r.llm.find(para) {
            let hit = prefix(&norm_ws(para), 200);
            let start = body
                .find(&prefix(para, 50))
                .map(|i| pos(body, i) + pos(para, m.start()));
            issue(out, "llm_meta_leak", &hit, start);
            break;
        }
    }
}

fn check_overcompression(b: &str, out: &mut Report) {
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
                out,
                "overcompress",
                &format!("len={len}, marks={marks}"),
                None,
            );
            out.put("sent_marks", json!(marks));
            out.put("mark_per_char", json!(round(ratio, 6)));
            out.put("overcompress_threshold", json!(round(threshold, 6)));
        }
    }
}

fn check_repeated_lines(ls: &[&str], out: &mut Report) {
    let mut freq = HashMap::<String, (usize, usize)>::new();
    let mut count = 0usize;
    for l in ls {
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
            out,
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
}
