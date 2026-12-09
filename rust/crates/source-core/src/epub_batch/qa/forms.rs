//! Frozen Russian inflection rules used by Python translation_gates.
//! These are a deliberately bounded lexical matcher, not a morphology engine.
use crate::translation_unicode::{casefold, nfkc};
use regex::Regex;
use std::{collections::BTreeSet, sync::OnceLock};

pub(super) fn tokens(text: &str) -> Vec<&str> {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| Regex::new(r"[0-9A-Za-zА-Яа-яЁё]+").unwrap())
        .find_iter(text)
        .map(|m| m.as_str())
        .collect()
}

pub(super) fn normalize(text: &str) -> String {
    casefold(&nfkc(text)).replace('ё', "е")
}

fn cyrillic(word: &str) -> bool {
    word.chars().all(|c| matches!(c, 'а'..='я' | 'ё'))
}

fn extend(out: &mut BTreeSet<String>, stem: &str, suffixes: &[&str]) {
    out.extend(suffixes.iter().map(|suffix| format!("{stem}{suffix}")));
}

struct Rule {
    endings: &'static [&'static str],
    singular: &'static [&'static str],
    plural: &'static [&'static str],
}

const RULES: &[Rule] = &[
    Rule {
        endings: &["ая"],
        singular: &["ая", "ой", "ую", "ою", "ые", "ых", "ым", "ыми"],
        plural: &[],
    },
    Rule {
        endings: &["яя"],
        singular: &["яя", "ей", "юю", "ею", "ие", "их", "им", "ими"],
        plural: &[],
    },
    Rule {
        endings: &["ый", "ой", "ое"],
        singular: &[
            "ый", "ой", "ая", "ое", "ые", "ого", "ому", "ым", "ом", "ую", "ою", "ых", "ыми",
        ],
        plural: &[],
    },
    Rule {
        endings: &["ее"],
        singular: &[
            "ий", "яя", "ее", "ие", "его", "ему", "им", "ем", "юю", "ею", "их", "ими",
        ],
        plural: &[],
    },
    Rule {
        endings: &["о"],
        singular: &["о", "а", "у", "ом", "е"],
        plural: &["", "а", "ам", "ами", "ах"],
    },
    Rule {
        endings: &["е"],
        singular: &["е", "я", "ю", "ем", "и"],
        plural: &["я", "й", "ям", "ями", "ях"],
    },
    Rule {
        endings: &["ы"],
        singular: &["ы", "ов", "ам", "ами", "ах"],
        plural: &[],
    },
    Rule {
        endings: &["и"],
        singular: &["и", "ов", "ев", "ам", "ями", "ах"],
        plural: &[],
    },
    Rule {
        endings: &["й", "ь"],
        singular: &["я", "ю", "ем", "е", "и", "ью"],
        plural: &["и", "ев", "ям", "ями", "ях"],
    },
    Rule {
        endings: &["ец"],
        singular: &["ец", "ца", "цу", "цом", "це"],
        plural: &["цы", "цов", "цам", "цами", "цах"],
    },
    Rule {
        endings: &["а"],
        singular: &["ы", "и", "е", "у", "ой", "ою"],
        plural: &["", "ам", "ами", "ах"],
    },
    Rule {
        endings: &["я"],
        singular: &["и", "е", "ю", "ей", "ею"],
        plural: &["и", "ь", "ям", "ями", "ях"],
    },
];

fn adjective_i(out: &mut BTreeSet<String>, word: &str, stem: &str, plural: bool) {
    let hard = ["кий", "гий", "хий"]
        .iter()
        .any(|ending| word.ends_with(ending));
    let forms: &[&str] = if hard {
        &[
            "ий", "ая", "ое", "ие", "ого", "ому", "им", "ом", "ую", "ою", "ых", "ыми",
        ]
    } else {
        &[
            "ий", "яя", "ее", "ие", "его", "ему", "им", "ем", "юю", "ею", "их", "ими",
        ]
    };
    extend(out, stem, forms);
    extend(out, stem, &["ий", "ия", "ию", "ием", "ии"]);
    if plural {
        extend(out, stem, &["ии", "иев", "иям", "иями", "иях"]);
    }
}

fn irregular(out: &mut BTreeSet<String>, word: &str) {
    let forms: &[&str] = match word {
        "люди" => &["люди", "людей", "людям", "людьми", "людях"],
        "замок" => &[
            "замок",
            "замка",
            "замку",
            "замком",
            "замке",
            "замки",
            "замков",
            "замкам",
            "замками",
            "замках",
        ],
        _ => &[],
    };
    out.extend(forms.iter().map(|s| (*s).to_owned()));
}

pub(super) fn inflections(expected: &str, plural: bool) -> BTreeSet<String> {
    let word = normalize(expected);
    let mut out = BTreeSet::from([word.clone()]);
    irregular(&mut out, &word);
    if word.chars().count() <= 2 || !cyrillic(&word) {
        return out;
    }
    if let Some(stem) = word.strip_suffix("ий") {
        adjective_i(&mut out, &word, stem, plural);
        return out;
    }
    for rule in RULES {
        if let Some(stem) = rule
            .endings
            .iter()
            .find_map(|ending| word.strip_suffix(ending))
        {
            extend(&mut out, stem, rule.singular);
            if plural {
                extend(&mut out, stem, rule.plural);
            }
            return out;
        }
    }
    extend(&mut out, &word, &["а", "я", "у", "ю", "ом", "ем", "е"]);
    if plural {
        extend(
            &mut out,
            &word,
            &["ы", "и", "ов", "ев", "ам", "ям", "ами", "ями", "ах", "ях"],
        );
    }
    out
}

pub(super) fn family_bases(expected: &str) -> BTreeSet<String> {
    let word = normalize(expected);
    let mut bases = BTreeSet::from([word.clone()]);
    let count = word.chars().count();
    if count < 5 || !cyrillic(&word) {
        return bases;
    }
    if word.ends_with(|c| "бвгджзклмнпрстфхцчшщ".contains(c)) {
        extend(&mut bases, &word, &["ка", "ский", "овый"]);
        bases.insert(format!("анти{word}ский"));
    }
    for (ending, suffix) in [("имость", "имый"), ("ность", "ный")] {
        if let Some(stem) = word.strip_suffix(ending).filter(|s| s.chars().count() >= 3) {
            bases.insert(format!("{stem}{suffix}"));
        }
    }
    if let Some(stem) = word.strip_suffix("ий").filter(|_| count > 4) {
        bases.insert(format!("{stem}иевый"));
    }
    bases
}
