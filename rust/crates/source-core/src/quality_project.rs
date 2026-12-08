//! Cross-chapter structural, length and duplication checks.
use crate::{
    book_text::{lf, trim},
    chapter_context::{field, truthy},
    quality_common::{cp, issue, n, norm_ws, round, sig, Report},
    translation_unicode::casefold,
};
use serde_json::{json, Value};
use std::collections::{BTreeMap, HashMap, HashSet};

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
    check_length_outliers(&rows, &mut result);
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
    check_global_boilerplate(&rows, &mut result);
    patches(result)
}

fn check_length_outliers(rows: &[Prepared], result: &mut BTreeMap<i64, Report>) {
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
        for row in rows {
            let l = row.len as f64;
            if l <= 0.0 || !(l < lo || l > hi) || median <= 0.0 {
                continue;
            }
            let ratio = l / median;
            if !(ratio < 0.35 || ratio > 2.8) {
                continue;
            }
            let metrics = json!({"chapter_len":row.len,"median_len":round(median,2),"ratio_to_median":round(ratio,3),"iqr_lo":round(lo,2),"iqr_hi":round(hi,2)});
            let b = bucket(result, row.id);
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
}

fn check_global_boilerplate(rows: &[Prepared], result: &mut BTreeMap<i64, Report>) {
    let mut freq = HashMap::<String, usize>::new();
    let mut local = HashMap::new();
    for r in rows {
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
        for r in rows {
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
            let b = bucket(result, r.id);
            b.add("global_boilerplate","global_boilerplate",&primary,None,json!({"chapters":freq[&primary],"share":round(freq[&primary] as f64/rows.len() as f64,4),"threshold":threshold,"hits":hits}));
            b.put("global_boilerplate_hits", json!(hits));
            b.put("global_boilerplate_count", json!(total));
        }
    }
}
