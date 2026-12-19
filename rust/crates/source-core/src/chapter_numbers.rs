//! Candidate for Python chapter_titles.extract_chapter_number_smart.
//! Scope: text titles, representable i64 results. Overflow is explicit, never a guessed number.
use regex::Regex;
use std::{fmt, sync::OnceLock};
use unicode_normalization::UnicodeNormalization;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct NumberOverflow;
impl fmt::Display for NumberOverflow {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("chapter number is outside the Rust i64 boundary")
    }
}
impl std::error::Error for NumberOverflow {}

fn py_space(ch: char) -> bool {
    ch.is_whitespace() || ('\u{001c}'..='\u{001f}').contains(&ch)
}
fn py_word(ch: char) -> bool {
    // Python re \w is alphanumeric plus underscore, not the broader regex crate \w.
    static RE: OnceLock<Regex> = OnceLock::new();
    let mut buffer = [0; 4];
    RE.get_or_init(|| Regex::new(r"\A[\p{L}\p{N}_]\z").expect("constant pattern"))
        .is_match(ch.encode_utf8(&mut buffer))
}
pub(crate) fn clean_title_shell(value: &str) -> String {
    let normalized: String = value.nfkc().collect();
    let mut text = normalized.trim_start_matches(|c| {
        matches!(
            c,
            '\u{feff}' | '\u{200b}' | '\u{200c}' | '\u{200d}' | '\u{2060}'
        )
    });
    text = text.trim_start_matches(py_space);
    let hashes = text.bytes().take(6).take_while(|b| *b == b'#').count();
    if hashes > 0 {
        text = &text[hashes..];
    }
    text = text.trim_matches(py_space);
    // Exactly one outer pair, after NFKC, as in the original Python helper.
    for (left, right) in [
        ('【', '】'),
        ('[', ']'),
        ('(', ')'),
        ('「', '」'),
        ('『', '』'),
        ('《', '》'),
        ('〈', '〉'),
        ('{', '}'),
    ] {
        if text.starts_with(left) && text.ends_with(right) && text.chars().count() > 2 {
            return text[left.len_utf8()..text.len() - right.len_utf8()]
                .trim_matches(py_space)
                .to_owned();
        }
    }
    text.to_owned()
}

// Decimal block zeros generated from CPython 3.13.5 unicodedata 15.1.0.
const DECIMAL_ZEROS: &[u32] = &[
    0x30, 0x660, 0x6f0, 0x7c0, 0x966, 0x9e6, 0xa66, 0xae6, 0xb66, 0xbe6, 0xc66, 0xce6, 0xd66,
    0xde6, 0xe50, 0xed0, 0xf20, 0x1040, 0x1090, 0x17e0, 0x1810, 0x1946, 0x19d0, 0x1a80, 0x1a90,
    0x1b50, 0x1bb0, 0x1c40, 0x1c50, 0xa620, 0xa8d0, 0xa900, 0xa9d0, 0xa9f0, 0xaa50, 0xabf0, 0xff10,
    0x104a0, 0x10d30, 0x11066, 0x110f0, 0x11136, 0x111d0, 0x112f0, 0x11450, 0x114d0, 0x11650,
    0x116c0, 0x11730, 0x118e0, 0x11950, 0x11c50, 0x11d50, 0x11da0, 0x11f50, 0x16a60, 0x16ac0,
    0x16b50, 0x1d7ce, 0x1d7d8, 0x1d7e2, 0x1d7ec, 0x1d7f6, 0x1e140, 0x1e2f0, 0x1e4f0, 0x1e950,
    0x1fbf0,
];
pub(crate) fn decimal_digit(ch: char) -> Option<i64> {
    let n = ch as u32;
    let pos = DECIMAL_ZEROS.partition_point(|zero| *zero <= n);
    if pos == 0 {
        return None;
    }
    let digit = n - DECIMAL_ZEROS[pos - 1];
    (digit < 10).then_some(digit as i64)
}
fn take_digits(text: &str) -> (&str, &str) {
    let end = text
        .char_indices()
        .find(|(_, ch)| decimal_digit(*ch).is_none())
        .map(|(i, _)| i)
        .unwrap_or(text.len());
    text.split_at(end)
}
pub(crate) fn parse_digits(digits: &str) -> Result<i64, NumberOverflow> {
    digits.chars().try_fold(0i64, |number, ch| {
        number
            .checked_mul(10)
            .and_then(|n| n.checked_add(decimal_digit(ch).expect("digit prefix")))
            .ok_or(NumberOverflow)
    })
}
fn word_before(text: &str, position: usize) -> bool {
    text[..position].chars().next_back().is_some_and(py_word)
}
fn word_after(text: &str, position: usize) -> bool {
    text[position..].chars().next().is_some_and(py_word)
}
fn numeric_after_prefix(text: &str, pattern: &Regex) -> Result<Option<i64>, NumberOverflow> {
    for found in pattern.find_iter(text) {
        if word_before(text, found.start()) {
            continue;
        }
        let rest = text[found.end()..]
            .trim_start_matches(py_space)
            .trim_start_matches(|c| matches!(c, '.' | '_' | '-' | '№' | '#'));
        let (digits, tail) = take_digits(rest);
        if !digits.is_empty() && !tail.chars().next().is_some_and(py_word) {
            return Ok(Some(parse_digits(digits)?));
        }
    }
    Ok(None)
}
fn numeric_chinese(text: &str) -> Result<Option<i64>, NumberOverflow> {
    for (pos, _) in text.match_indices('第') {
        let rest = text[pos + '第'.len_utf8()..].trim_start_matches(py_space);
        let (digits, tail) = take_digits(rest);
        let tail = tail.trim_start_matches(py_space);
        if digits.is_empty() {
            continue;
        }
        if let Some(ch @ ('章' | '节' | '回')) = tail.chars().next() {
            if !tail[ch.len_utf8()..].chars().next().is_some_and(py_word) {
                return Ok(Some(parse_digits(digits)?));
            }
        }
    }
    Ok(None)
}

// Generated from the five dictionaries in the immutable Python source, with their precedence.
// Sorted by UTF-8 lexical order for deterministic binary search.
const RUSSIAN_WORDS: &[(&str, (i64, bool))] = &[
    ("восемнадцатая", (18, true)),
    ("восемнадцатый", (18, true)),
    ("восемнадцать", (18, false)),
    ("восемь", (8, false)),
    ("восемьдесят", (80, false)),
    ("восемьсот", (800, false)),
    ("восьмая", (8, true)),
    ("восьмидесятая", (80, true)),
    ("восьмидесятый", (80, true)),
    ("восьмого", (8, true)),
    ("восьмое", (8, true)),
    ("восьмой", (8, true)),
    ("восьмую", (8, true)),
    ("вторая", (2, true)),
    ("второго", (2, true)),
    ("второе", (2, true)),
    ("второй", (2, true)),
    ("вторую", (2, true)),
    ("два", (2, false)),
    ("двадцатая", (20, true)),
    ("двадцатый", (20, true)),
    ("двадцать", (20, false)),
    ("две", (2, false)),
    ("двенадцатая", (12, true)),
    ("двенадцатый", (12, true)),
    ("двенадцать", (12, false)),
    ("двести", (200, false)),
    ("девяностая", (90, true)),
    ("девяносто", (90, false)),
    ("девяностый", (90, true)),
    ("девятая", (9, true)),
    ("девятнадцатая", (19, true)),
    ("девятнадцатый", (19, true)),
    ("девятнадцать", (19, false)),
    ("девятого", (9, true)),
    ("девятое", (9, true)),
    ("девятую", (9, true)),
    ("девятый", (9, true)),
    ("девять", (9, false)),
    ("девятьсот", (900, false)),
    ("десятая", (10, true)),
    ("десятое", (10, true)),
    ("десятую", (10, true)),
    ("десятый", (10, true)),
    ("десять", (10, false)),
    ("ноль", (0, false)),
    ("один", (1, false)),
    ("одиннадцатая", (11, true)),
    ("одиннадцатый", (11, true)),
    ("одиннадцать", (11, false)),
    ("одна", (1, false)),
    ("одно", (1, false)),
    ("первая", (1, true)),
    ("первого", (1, true)),
    ("первое", (1, true)),
    ("первой", (1, true)),
    ("первую", (1, true)),
    ("первый", (1, true)),
    ("пятая", (5, true)),
    ("пятидесятая", (50, true)),
    ("пятидесятый", (50, true)),
    ("пятнадцатая", (15, true)),
    ("пятнадцатый", (15, true)),
    ("пятнадцать", (15, false)),
    ("пятое", (5, true)),
    ("пятой", (5, true)),
    ("пятую", (5, true)),
    ("пятый", (5, true)),
    ("пять", (5, false)),
    ("пятьдесят", (50, false)),
    ("пятьсот", (500, false)),
    ("седьмая", (7, true)),
    ("седьмого", (7, true)),
    ("седьмое", (7, true)),
    ("седьмой", (7, true)),
    ("седьмую", (7, true)),
    ("семидесятая", (70, true)),
    ("семидесятый", (70, true)),
    ("семнадцатая", (17, true)),
    ("семнадцатый", (17, true)),
    ("семнадцать", (17, false)),
    ("семь", (7, false)),
    ("семьдесят", (70, false)),
    ("семьсот", (700, false)),
    ("сорок", (40, false)),
    ("сороковая", (40, true)),
    ("сороковой", (40, true)),
    ("сто", (100, false)),
    ("третий", (3, true)),
    ("третье", (3, true)),
    ("третьего", (3, true)),
    ("третьей", (3, true)),
    ("третью", (3, true)),
    ("третья", (3, true)),
    ("три", (3, false)),
    ("тридцатая", (30, true)),
    ("тридцатый", (30, true)),
    ("тридцать", (30, false)),
    ("тринадцатая", (13, true)),
    ("тринадцатый", (13, true)),
    ("тринадцать", (13, false)),
    ("триста", (300, false)),
    ("четвертая", (4, true)),
    ("четвертое", (4, true)),
    ("четвертой", (4, true)),
    ("четвертую", (4, true)),
    ("четвертый", (4, true)),
    ("четыре", (4, false)),
    ("четыреста", (400, false)),
    ("четырнадцатая", (14, true)),
    ("четырнадцатый", (14, true)),
    ("четырнадцать", (14, false)),
    ("шестая", (6, true)),
    ("шестидесятая", (60, true)),
    ("шестидесятый", (60, true)),
    ("шестнадцатая", (16, true)),
    ("шестнадцатый", (16, true)),
    ("шестнадцать", (16, false)),
    ("шестого", (6, true)),
    ("шестое", (6, true)),
    ("шестой", (6, true)),
    ("шестую", (6, true)),
    ("шесть", (6, false)),
    ("шестьдесят", (60, false)),
    ("шестьсот", (600, false)),
];

fn russian_word(word: &str) -> Option<(i64, bool)> {
    RUSSIAN_WORDS
        .binary_search_by_key(&word, |(key, _)| *key)
        .ok()
        .map(|index| RUSSIAN_WORDS[index].1)
}
pub(crate) fn russian_prefix_span(text: &str) -> Result<(Option<i64>, usize), NumberOverflow> {
    static TOKENS: OnceLock<Regex> = OnceLock::new();
    let tokens = TOKENS.get_or_init(|| Regex::new(r"[А-Яа-яЁё]+").unwrap());
    let (mut total, mut current, mut found, mut consumed) = (0i64, 0i64, false, 0usize);
    for token in tokens.find_iter(text) {
        let word = token.as_str().to_lowercase().replace('ё', "е");
        if let Some((number, ordinal)) = russian_word(&word) {
            current = current.checked_add(number).ok_or(NumberOverflow)?;
            found = true;
            consumed = token.end();
            if ordinal {
                break;
            }
        } else if matches!(word.as_str(), "тысяча" | "тысячи" | "тысяч") {
            total = total
                .checked_add(current.max(1).checked_mul(1000).ok_or(NumberOverflow)?)
                .ok_or(NumberOverflow)?;
            current = 0;
            found = true;
            consumed = token.end();
        } else if found {
            break;
        } else {
            return Ok((None, 0));
        }
    }
    if found {
        Ok((
            Some(total.checked_add(current).ok_or(NumberOverflow)?),
            consumed,
        ))
    } else {
        Ok((None, 0))
    }
}
fn parse_russian_prefix(text: &str) -> Result<Option<i64>, NumberOverflow> {
    Ok(russian_prefix_span(text)?.0)
}

pub fn extract_chapter_number_smart(title: &str) -> Result<Option<i64>, NumberOverflow> {
    static RU: OnceLock<Regex> = OnceLock::new();
    static EN: OnceLock<Regex> = OnceLock::new();
    let ru = RU.get_or_init(|| Regex::new(r"(?i:глава)").expect("constant pattern"));
    let en = EN.get_or_init(|| Regex::new(r"(?i:chapter|ch)").expect("constant pattern"));
    let text = clean_title_shell(title);
    // Python searches by pattern priority over the entire title, not earliest cross-language match.
    if let Some(number) = numeric_after_prefix(&text, ru)? {
        return Ok(Some(number));
    }
    if let Some(number) = numeric_after_prefix(&text, en)? {
        return Ok(Some(number));
    }
    if let Some(number) = numeric_chinese(&text)? {
        return Ok(Some(number));
    }
    for prefix in ru.find_iter(&text) {
        if word_before(&text, prefix.start()) || word_after(&text, prefix.end()) {
            continue;
        }
        // Equivalent to Python re.search(...\s*(.*)$) after shell stripping; dot excludes LF.
        let rest = text[prefix.end()..].trim_start_matches(py_space);
        if rest.contains('\n') {
            continue;
        }
        return parse_russian_prefix(rest);
    }
    Ok(None)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::chapter_order::{canonical_indices, ChapterEntry};

    #[test]
    fn priority_and_boundaries() {
        for (text, expected) in [
            ("Chapter 2. Глава 7", Some(7)),
            ("第9章 A Chapter 3", Some(3)),
            ("第9章标题", None),
            ("xChapter 3", None),
            ("Глава 7a", None),
            ("Глава 7_foo", None),
            ("第9章 标题", Some(9)),
            ("Chapter 000", Some(0)),
            ("Глава №2", None),
            ("Глава -3", Some(3)),
        ] {
            assert_eq!(extract_chapter_number_smart(text), Ok(expected), "{text}");
        }
    }
    #[test]
    fn unicode_and_shell() {
        for (text, expected) in [
            ("\u{feff}### 【第００７章 标题】", Some(7)),
            ("Ｃｈａｐｔｅｒ １２", Some(12)),
            ("Глава ١٢", Some(12)),
            ("Chapter 𝟡", Some(9)),
            ("Глава четырнадцатая", Some(14)),
            ("ГЛАВА тысяча двести тридцать четвёртая", Some(1234)),
            ("Глава XYZ первая", Some(1)),
            ("Глава неизвестная первая", None),
            ("Глава неизвестная\nГлава первая", Some(1)),
        ] {
            assert_eq!(extract_chapter_number_smart(text), Ok(expected), "{text}");
        }
    }
    #[test]
    fn overflow_is_explicit() {
        assert_eq!(
            extract_chapter_number_smart("Chapter 9223372036854775807"),
            Ok(Some(i64::MAX))
        );
        assert_eq!(
            extract_chapter_number_smart("Chapter 9223372036854775808"),
            Err(NumberOverflow)
        );
        assert_eq!(
            extract_chapter_number_smart("Chapter 9223372036854775808x"),
            Ok(None)
        );
    }
    #[test]
    fn compose_with_conservative_order_policy() {
        let titles = ["Глава третья", "第1章 标题", "Chapter 2"];
        let entries = titles
            .iter()
            .map(|title| ChapterEntry {
                title_number: extract_chapter_number_smart(title).unwrap(),
                chapter_index: None,
            })
            .collect::<Vec<_>>();
        let (positions, analysis) = canonical_indices(&entries);
        assert!(analysis.safe_reorder);
        assert_eq!(positions, vec![1, 2, 0]);
    }
}

// Original chapter-number and title diagnostics used by the desktop card.
pub mod card_read_model;
