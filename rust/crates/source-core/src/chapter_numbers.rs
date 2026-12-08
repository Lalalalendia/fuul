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
fn russian_word(word: &str) -> Option<(i64, bool)> {
    match word {
        "сто" => Some((100, false)),
        "двести" => Some((200, false)),
        "триста" => Some((300, false)),
        "четыреста" => Some((400, false)),
        "пятьсот" => Some((500, false)),
        "шестьсот" => Some((600, false)),
        "семьсот" => Some((700, false)),
        "восемьсот" => Some((800, false)),
        "девятьсот" => Some((900, false)),
        "двадцать" => Some((20, false)),
        "тридцать" => Some((30, false)),
        "сорок" => Some((40, false)),
        "пятьдесят" => Some((50, false)),
        "шестьдесят" => Some((60, false)),
        "семьдесят" => Some((70, false)),
        "восемьдесят" => Some((80, false)),
        "девяносто" => Some((90, false)),
        "десять" => Some((10, false)),
        "одиннадцать" => Some((11, false)),
        "двенадцать" => Some((12, false)),
        "тринадцать" => Some((13, false)),
        "четырнадцать" => Some((14, false)),
        "пятнадцать" => Some((15, false)),
        "шестнадцать" => Some((16, false)),
        "семнадцать" => Some((17, false)),
        "восемнадцать" => Some((18, false)),
        "девятнадцать" => Some((19, false)),
        "ноль" => Some((0, false)),
        "один" => Some((1, false)),
        "одна" => Some((1, false)),
        "одно" => Some((1, false)),
        "два" => Some((2, false)),
        "две" => Some((2, false)),
        "три" => Some((3, false)),
        "четыре" => Some((4, false)),
        "пять" => Some((5, false)),
        "шесть" => Some((6, false)),
        "семь" => Some((7, false)),
        "восемь" => Some((8, false)),
        "девять" => Some((9, false)),
        "первый" => Some((1, true)),
        "первая" => Some((1, true)),
        "первое" => Some((1, true)),
        "первую" => Some((1, true)),
        "первой" => Some((1, true)),
        "первого" => Some((1, true)),
        "второй" => Some((2, true)),
        "вторая" => Some((2, true)),
        "второе" => Some((2, true)),
        "вторую" => Some((2, true)),
        "второго" => Some((2, true)),
        "третий" => Some((3, true)),
        "третья" => Some((3, true)),
        "третье" => Some((3, true)),
        "третью" => Some((3, true)),
        "третьей" => Some((3, true)),
        "третьего" => Some((3, true)),
        "четвертый" => Some((4, true)),
        "четвертая" => Some((4, true)),
        "четвертое" => Some((4, true)),
        "четвертую" => Some((4, true)),
        "четвертой" => Some((4, true)),
        "пятый" => Some((5, true)),
        "пятая" => Some((5, true)),
        "пятое" => Some((5, true)),
        "пятую" => Some((5, true)),
        "пятой" => Some((5, true)),
        "шестой" => Some((6, true)),
        "шестая" => Some((6, true)),
        "шестое" => Some((6, true)),
        "шестую" => Some((6, true)),
        "шестого" => Some((6, true)),
        "седьмой" => Some((7, true)),
        "седьмая" => Some((7, true)),
        "седьмое" => Some((7, true)),
        "седьмую" => Some((7, true)),
        "седьмого" => Some((7, true)),
        "восьмой" => Some((8, true)),
        "восьмая" => Some((8, true)),
        "восьмое" => Some((8, true)),
        "восьмую" => Some((8, true)),
        "восьмого" => Some((8, true)),
        "девятый" => Some((9, true)),
        "девятая" => Some((9, true)),
        "девятое" => Some((9, true)),
        "девятую" => Some((9, true)),
        "девятого" => Some((9, true)),
        "десятый" => Some((10, true)),
        "десятая" => Some((10, true)),
        "десятое" => Some((10, true)),
        "десятую" => Some((10, true)),
        "одиннадцатый" => Some((11, true)),
        "одиннадцатая" => Some((11, true)),
        "двенадцатый" => Some((12, true)),
        "двенадцатая" => Some((12, true)),
        "тринадцатый" => Some((13, true)),
        "тринадцатая" => Some((13, true)),
        "четырнадцатый" => Some((14, true)),
        "четырнадцатая" => Some((14, true)),
        "пятнадцатый" => Some((15, true)),
        "пятнадцатая" => Some((15, true)),
        "шестнадцатый" => Some((16, true)),
        "шестнадцатая" => Some((16, true)),
        "семнадцатый" => Some((17, true)),
        "семнадцатая" => Some((17, true)),
        "восемнадцатый" => Some((18, true)),
        "восемнадцатая" => Some((18, true)),
        "девятнадцатый" => Some((19, true)),
        "девятнадцатая" => Some((19, true)),
        "двадцатый" => Some((20, true)),
        "двадцатая" => Some((20, true)),
        "тридцатый" => Some((30, true)),
        "тридцатая" => Some((30, true)),
        "сороковой" => Some((40, true)),
        "сороковая" => Some((40, true)),
        "пятидесятый" => Some((50, true)),
        "пятидесятая" => Some((50, true)),
        "шестидесятый" => Some((60, true)),
        "шестидесятая" => Some((60, true)),
        "семидесятый" => Some((70, true)),
        "семидесятая" => Some((70, true)),
        "восьмидесятый" => Some((80, true)),
        "восьмидесятая" => Some((80, true)),
        "девяностый" => Some((90, true)),
        "девяностая" => Some((90, true)),
        _ => None,
    }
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
