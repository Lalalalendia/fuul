//! Source-owned rendering and conservative source-aware contamination checks.
//! Port of the original translation_units.py, not a new linguistic detector.
use crate::{
    book_text::{trim, Result},
    chapter_context::{field, list, string},
    html_markers::render_marked_source,
    html_media::{prepare_placeholders, restore_placeholders},
    translation_atoms::domain_rows,
    translation_salvage::{leaks, salvage},
};
use regex::Regex;
use serde_json::{json, Value};
use std::{
    collections::{HashMap, HashSet},
    sync::OnceLock,
};

fn normalize(s: &str) -> String {
    static RE: OnceLock<Regex> = OnceLock::new();
    let re = RE.get_or_init(|| {
        Regex::new(r"[^0-9A-Za-zА-Яа-яЁё\u{3400}-\u{9fff}\u{f900}-\u{faff}]+").unwrap()
    });
    trim(&re.replace_all(&s.to_lowercase().replace('ё', "е"), " ")).to_owned()
}
fn cp(s: &str) -> usize {
    s.chars().count()
}
fn div(n: usize, d: usize) -> f64 {
    n as f64 / d.max(1) as f64
}
/// Python difflib.SequenceMatcher(None, a, b), default autojunk, no junk filter.
/// Longest contiguous matches with earliest a/b tie breaking; popular items
/// are omitted from the index but may extend a selected matching block.
pub fn sequence_ratio(a: &str, b: &str) -> f64 {
    let a = a.chars().collect::<Vec<_>>();
    let b = b.chars().collect::<Vec<_>>();
    if a.is_empty() && b.is_empty() {
        return 1.0;
    }
    let mut b2j = HashMap::<char, Vec<usize>>::new();
    for (j, &c) in b.iter().enumerate() {
        b2j.entry(c).or_default().push(j);
    }
    if b.len() >= 200 {
        let threshold = b.len() / 100 + 1;
        b2j.retain(|_, positions| positions.len() <= threshold);
    }
    let mut queue = vec![(0, a.len(), 0, b.len())];
    let mut matched = 0usize;
    while let Some((alo, ahi, blo, bhi)) = queue.pop() {
        let (bi, bj, size) = longest_match(&a, &b, &b2j, (alo, ahi, blo, bhi));
        if size == 0 {
            continue;
        }
        matched += size;
        if alo < bi && blo < bj {
            queue.push((alo, bi, blo, bj));
        }
        if bi + size < ahi && bj + size < bhi {
            queue.push((bi + size, ahi, bj + size, bhi));
        }
    }
    2.0 * matched as f64 / (a.len() + b.len()) as f64
}
fn longest_match(
    a: &[char],
    b: &[char],
    b2j: &HashMap<char, Vec<usize>>,
    (alo, ahi, blo, bhi): (usize, usize, usize, usize),
) -> (usize, usize, usize) {
    let (mut bi, mut bj, mut size) = (alo, blo, 0usize);
    let mut previous = HashMap::<usize, usize>::new();
    for i in alo..ahi {
        let mut next = HashMap::new();
        if let Some(positions) = b2j.get(&a[i]) {
            for &j in positions {
                if j < blo {
                    continue;
                }
                if j >= bhi {
                    break;
                }
                let k = j
                    .checked_sub(1)
                    .and_then(|k| previous.get(&k))
                    .copied()
                    .unwrap_or(0)
                    + 1;
                next.insert(j, k);
                if k > size {
                    bi = i + 1 - k;
                    bj = j + 1 - k;
                    size = k;
                }
            }
        }
        previous = next;
    }
    while bi > alo && bj > blo && a[bi - 1] == b[bj - 1] {
        bi -= 1;
        bj -= 1;
        size += 1;
    }
    while bi + size < ahi && bj + size < bhi && a[bi + size] == b[bj + size] {
        size += 1;
    }
    (bi, bj, size)
}

fn sorted_pair<'a>(a: &'a str, b: &'a str) -> (&'a str, &'a str) {
    if cp(a) <= cp(b) {
        (a, b)
    } else {
        (b, a)
    }
}
fn allow_same_source(a: &str, b: &str) -> bool {
    let a = normalize(a);
    let b = normalize(b);
    if a.is_empty() || b.is_empty() {
        return false;
    }
    if a == b {
        return true;
    }
    let (s, l) = sorted_pair(&a, &b);
    let n = cp(s);
    let ratio = sequence_ratio(s, l);
    (n >= 24 && ratio >= 0.92) || (n >= 12 && ratio >= 0.96)
}
fn near_duplicate(a: &str, b: &str) -> bool {
    if cp(a).min(cp(b)) < 36 {
        return false;
    }
    if a == b {
        return true;
    }
    let (s, l) = sorted_pair(a, b);
    if cp(s) >= 48 && l.contains(s) && div(cp(s), cp(l)) >= 0.78 {
        return true;
    }
    if sequence_ratio(a, b) >= 0.90 {
        return true;
    }
    let a = a.split_whitespace().collect::<HashSet<_>>();
    let b = b.split_whitespace().collect::<HashSet<_>>();
    a.len().min(b.len()) >= 6 && div(a.intersection(&b).count(), a.union(&b).count()) >= 0.86
}
fn short_spill(a: &str, b: &str) -> bool {
    if cp(a).min(cp(b)) < 12 {
        return false;
    }
    let (s, l) = sorted_pair(a, b);
    let a = s.split_whitespace().collect::<Vec<_>>();
    let b = l.split_whitespace().collect::<Vec<_>>();
    if !(2..=12).contains(&a.len()) {
        return false;
    }
    if s == l {
        return true;
    }
    let fraction = div(cp(s), cp(l));
    if l.contains(s) && (l.starts_with(s) || l.ends_with(s)) && fraction >= 0.42 {
        return true;
    }
    if a.len() > 8 {
        return false;
    }
    if l.contains(s) && fraction >= 0.42 {
        return true;
    }
    let a = a.into_iter().collect::<HashSet<_>>();
    let b = b.into_iter().collect::<HashSet<_>>();
    div(a.intersection(&b).count(), a.len()) >= 0.90 && sequence_ratio(s, l) >= 0.44
}
pub fn contamination(
    left: &str,
    right: &str,
    left_source: &str,
    right_source: &str,
    short: bool,
) -> bool {
    let a = normalize(left);
    let b = normalize(right);
    if a.is_empty() || b.is_empty() || allow_same_source(left_source, right_source) {
        return false;
    }
    if short && short_spill(&a, &b) {
        return true;
    }
    if cp(&a).min(cp(&b)) < 60 {
        return false;
    }
    if near_duplicate(&a, &b) {
        return true;
    }
    let at = a.split_whitespace().collect::<Vec<_>>();
    let bt = b.split_whitespace().collect::<Vec<_>>();
    if at.len().min(bt.len()) < 10 {
        return false;
    }
    let aset = at.iter().copied().collect::<HashSet<_>>();
    let bset = bt.iter().copied().collect::<HashSet<_>>();
    let inter = aset.intersection(&bset).count();
    let jaccard = div(inter, aset.union(&bset).count());
    let containment = div(inter, aset.len().min(bset.len()));
    let ratio = sequence_ratio(&a, &b);
    let ash = at
        .windows(3)
        .map(|w| [w[0], w[1], w[2]])
        .collect::<HashSet<_>>();
    let bsh = bt
        .windows(3)
        .map(|w| [w[0], w[1], w[2]])
        .collect::<HashSet<_>>();
    let sh = div(ash.intersection(&bsh).count(), ash.len().min(bsh.len()));
    let (s, l) = sorted_pair(&a, &b);
    if l.contains(s) && div(cp(s), cp(l)) >= 0.58 {
        return true;
    }
    (jaccard >= 0.62 && ratio >= 0.50)
        || (containment >= 0.64 && jaccard >= 0.44 && sh >= 0.20)
        || (sh >= 0.42 && jaccard >= 0.52)
}
fn ids(segment: &Value) -> Vec<String> {
    list(&segment["covers"]).iter().map(string).collect()
}
fn atom_index(coverage: &Value) -> HashMap<String, &Value> {
    list(&coverage["atoms"])
        .iter()
        .map(|a| (field(a, "atom_id"), a))
        .collect()
}
fn order(atom: &Value) -> i64 {
    atom["order"].as_i64().unwrap_or(0)
}
fn sources(covers: &[String], atoms: &HashMap<String, &Value>) -> Vec<String> {
    covers
        .iter()
        .filter_map(|a| atoms.get(a).map(|v| field(v, "source_text")))
        .collect()
}
fn debt(
    kind: &str,
    job: &str,
    covers: &[String],
    atoms: &HashMap<String, &Value>,
    text: &str,
    reason: &str,
) -> Value {
    json!({"debt_kind":kind,"job_id":job,"atom_ids":covers,"source_texts":sources(covers,atoms),"current_translation":text,"reason":reason})
}
pub fn duplicate_debts(coverage: &Value) -> Vec<Value> {
    let atoms = atom_index(coverage);
    let mut ordered = list(&coverage["segments"]).iter().collect::<Vec<_>>();
    ordered.sort_by_key(|s| {
        ids(s)
            .iter()
            .filter_map(|a| atoms.get(a).map(|v| order(v)))
            .min()
            .unwrap_or(1_000_000_000)
    });
    let mut debts = Vec::new();
    let mut seen = HashSet::new();
    for pair in ordered.windows(2) {
        let (l, r) = (pair[0], pair[1]);
        let (li, ri) = (ids(l), ids(r));
        let lo = li
            .iter()
            .filter_map(|a| atoms.get(a).map(|v| order(v)))
            .max();
        let ro = ri
            .iter()
            .filter_map(|a| atoms.get(a).map(|v| order(v)))
            .min();
        if lo.is_none() || ro.is_none() || lo.and_then(|n| n.checked_add(1)) != ro {
            continue;
        }
        let (ls, rs) = (sources(&li, &atoms).join(""), sources(&ri, &atoms).join(""));
        let short = l["origin"] == "debt_repair" || r["origin"] == "debt_repair";
        let (lt, rt) = (field(l, "translation"), field(r, "translation"));
        if !contamination(&lt, &rt, &ls, &rs, short) {
            continue;
        }
        let covers = li.into_iter().chain(ri).collect::<Vec<_>>();
        if covers.is_empty() || !seen.insert(covers.clone()) {
            continue;
        }
        debts.push(debt(
            "completeness",
            &field(coverage, "job_id"),
            &covers,
            &atoms,
            &format!("{lt}\n{rt}"),
            "adjacent_target_contamination_suspected",
        ));
    }
    debts
}
pub fn render(marked: &str, coverage: &Value) -> Result<Value> {
    let atoms = atom_index(coverage);
    let atom_rows = list(&coverage["atoms"]);
    let segments = list(&coverage["segments"]);
    let mut debts = duplicate_debts(coverage);
    let covered = segments.iter().flat_map(ids).collect::<HashSet<_>>();
    let exact = segments.iter().map(ids).collect::<HashSet<_>>();
    for row in domain_rows(atom_rows) {
        let expected = list(&row[1]).iter().map(string).collect::<Vec<_>>();
        if !expected.iter().all(|i| covered.contains(i)) || exact.contains(&expected) {
            continue;
        }
        let current = segments
            .iter()
            .filter(|s| ids(s).iter().any(|i| expected.contains(i)))
            .map(|s| field(s, "translation"))
            .collect::<Vec<_>>()
            .join("\n");
        debts.push(debt(
            "alignment",
            &field(coverage, "job_id"),
            &expected,
            &atoms,
            &current,
            "render_domain_contract_mismatch",
        ));
    }
    let mut replacements = Vec::new();
    for s in segments {
        let covers = ids(s);
        if covers.is_empty() || covers.iter().any(|id| !atoms.contains_key(id)) {
            return Err("Render plan source atom missing".into());
        }
        let domain = covers
            .iter()
            .map(|id| field(atoms[id], "render_domain_id"))
            .collect::<HashSet<_>>();
        let text = field(s, "translation");
        let job = field(s, "job_id");
        if covers.len() > 1 && (domain.len() != 1 || domain.contains("")) {
            debts.push(debt(
                "alignment",
                &job,
                &covers,
                &atoms,
                &text,
                "cross_render_domain_many_to_one",
            ));
            replacements.push((covers, None));
            continue;
        }
        let source = sources(&covers, &atoms).join("");
        let cleaned = salvage(&text, &source);
        if !cleaned.safe || !leaks(&cleaned.text, &source).is_empty() {
            debts.push(debt(
                "completeness",
                &job,
                &covers,
                &atoms,
                &text,
                "markup_leak_after_reconcile",
            ));
            replacements.push((covers, None));
            continue;
        }
        replacements.push((covers, Some(cleaned.text)));
    }
    let html = render_marked_source(marked, &replacements)?;
    Ok(
        json!({"rendered_html":if list(&coverage["missing_atom_ids"]).is_empty()&&debts.is_empty(){Some(html)}else{None},"debts":debts}),
    )
}
pub fn prepare_media(raw: &str, maps_only: bool) -> Value {
    prepare_placeholders(raw, maps_only)
}
pub fn restore_media(translated: &str, prepared: &Value) -> String {
    restore_placeholders(translated, prepared)
}
