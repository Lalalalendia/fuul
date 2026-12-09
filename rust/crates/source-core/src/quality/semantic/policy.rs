//! Runtime evidence demotion rules from the frozen semantic auditor.
use crate::chapter_context::list;
use regex::Regex;
use serde_json::{json, Value};
use std::sync::OnceLock;

const BASES: &[&str] = &[
    "SOURCE_EXPLICIT",
    "GLOSSARY_BINDING",
    "BOOK_CONFIRMED",
    "INFERENCE",
    "EXTERNAL_KNOWLEDGE",
];

struct Patterns {
    gender: Regex,
    canon: Regex,
    explicit_gender: Regex,
    hedge: Regex,
    external: Regex,
}

fn patterns() -> &'static Patterns {
    static RE: OnceLock<Patterns> = OnceLock::new();
    RE.get_or_init(|| Patterns {
        gender: Regex::new(r#"(?i)(?:пол\b|\bрод\b|гендер|gender|мужчин|женщин|мужск|женск|\bmale\b|\bfemale\b|королев[аы]|корол[ья])"#).unwrap(),
        canon: Regex::new(r#"(?i)(?:канон|canonical|глоссар|по\s+лору|в\s+этом\s+произведен|в\s+данном\s+произведен|известно,?\s+что)"#).unwrap(),
        explicit_gender: Regex::new(r#"(?:她|他|女性|男性|女人|男人|女孩|男孩|女子|男子)"#).unwrap(),
        hedge: Regex::new(r#"(?i)(?:\bможет\s+(?:быть|относиться|означать|указывать|свидетельствовать|подразумевать|являться|привести|создавать)\b|\bвозможн[оаы]?\b|\bвероятн[оаы]?\b|\bобычно\b|\bкак\s+правило\b|\bпохоже\b|\bдопустим[оаы]?\b|\bскорее\s+всего\b|\bпредположительн[оаы]?\b|\bне\s+исключено\b|\bmay\b|\bmight\b|\bcould\b|\bpossibly\b|\bprobably\b|\blikely\b|\busually\b|\btypically\b|\bappears?\b|\bseems?\b|\bperhaps\b)"#).unwrap(),
        external: Regex::new(r#"(?i)(?:\bjojo\b|\bking\s+crimson\b|\bfate\b|\bmash\s+kyrielight\b|\bfranchise\b|\bfandom\b|фандом|поп[-\s]?культур|отсылк|друг(?:ом|ого)\s+произведен|вселенн(?:ой|ая)|интернет[-\s]?сленг|в\s+китайск(?:ом|ой)\s+язык|в\s+фэнтези[-\s]?(?:произведен|терминолог)|стандартн(?:ое|ый|ая)\s+(?:слово|перевод|термин)|\bmind\s+flayer\b|\billithid\b|\bintellect\s+devourer\b|известн[оаы]?\s+как|reference\s+to|allusion\s+to)"#).unwrap(),
    })
}

fn matching<'a>(authority: &'a Value, collection: &str, key: &str, excerpt: &str) -> Vec<&'a str> {
    list(&authority[collection])
        .iter()
        .filter_map(|row| row[key].as_str())
        .filter(|s| !s.is_empty() && excerpt.contains(s))
        .collect()
}

struct Evidence<'a> {
    model: &'a str,
    effective: &'a str,
    uncertain: bool,
    reasons: Vec<&'static str>,
    glossary: Vec<&'a str>,
    book: Vec<&'a str>,
}

impl Evidence<'_> {
    fn demote(&mut self, basis: &'static str, reason: &'static str) {
        self.effective = basis;
        self.uncertain = true;
        self.reasons.push(reason);
    }
    fn grounded(&self) -> bool {
        !self.glossary.is_empty() || !self.book.is_empty()
    }
    fn apply(&mut self, message: &str, source: &str) {
        let p = patterns();
        if p.external.is_match(message) {
            if !self.grounded() {
                self.demote(
                    "EXTERNAL_KNOWLEDGE",
                    "external_knowledge_without_runtime_authority",
                );
            } else if !self.glossary.is_empty() {
                self.effective = "GLOSSARY_BINDING";
                self.reasons.push("external_reference_grounded_by_glossary");
            } else {
                self.effective = "BOOK_CONFIRMED";
                self.reasons
                    .push("external_reference_grounded_by_book_authority");
            }
        } else if p.hedge.is_match(message) {
            self.demote("INFERENCE", "epistemic_hedge");
        } else if p.gender.is_match(message)
            && !p.explicit_gender.is_match(source)
            && !self.grounded()
        {
            self.demote("INFERENCE", "gender_or_identity_not_explicit");
        } else {
            match self.model {
                "GLOSSARY_BINDING" if self.glossary.is_empty() => {
                    self.demote("INFERENCE", "missing_glossary_binding")
                }
                "BOOK_CONFIRMED" if self.book.is_empty() => {
                    self.demote("INFERENCE", "missing_book_confirmation")
                }
                "INFERENCE" | "EXTERNAL_KNOWLEDGE" => {
                    self.uncertain = true;
                    self.reasons.push("model_declared_non_explicit_basis");
                }
                _ => {}
            }
        }
        if p.canon.is_match(message) && !self.grounded() {
            self.demote("INFERENCE", "canon_assertion_without_authority");
        }
    }

    fn result(self) -> Value {
        let allowed = !self.uncertain
            && matches!(
                self.effective,
                "SOURCE_EXPLICIT" | "GLOSSARY_BINDING" | "BOOK_CONFIRMED"
            );
        json!({"model_evidence_basis":self.model,"effective_evidence_basis":self.effective,
            "uncertain":self.uncertain,"repair_allowed":allowed,"demotion_reasons":self.reasons,
            "authority_matches":self.glossary,"book_matches":self.book})
    }
}

pub(super) fn evaluate(
    raw: &str,
    message: &str,
    source: &str,
    confidence: f64,
    uncertain: bool,
    authority: &Value,
) -> Value {
    let valid = BASES.contains(&raw);
    let model = if valid { raw } else { "INFERENCE" };
    let mut policy = Evidence {
        model,
        effective: model,
        uncertain: uncertain || confidence < 0.75 || !valid,
        reasons: if valid {
            vec![]
        } else {
            vec!["invalid_evidence_basis"]
        },
        glossary: matching(authority, "required", "s", source),
        book: matching(authority, "book_confirmed", "source_key", source),
    };
    policy.apply(message, source);
    policy.result()
}
