//! Shared QC result assembly and canonical signatures.
use crate::book_text::{py_space, trim};
use serde_json::{json, Value};
use sha1::{Digest, Sha1};

pub(crate) fn cp(s: &str) -> usize {
    s.chars().count()
}
pub(crate) fn prefix(s: &str, n: usize) -> String {
    s.chars().take(n).collect()
}
pub(crate) fn norm_ws(s: &str) -> String {
    trim(s)
        .split(py_space)
        .filter(|x| !x.is_empty())
        .collect::<Vec<_>>()
        .join(" ")
}
pub(crate) fn round(v: f64, n: i32) -> f64 {
    let f = 10f64.powi(n);
    (v * f).round_ties_even() / f
}
pub(crate) fn sig(s: &str) -> String {
    format!("{:x}", Sha1::digest(norm_ws(&s.to_lowercase()).as_bytes()))
}
pub(crate) fn severity(flags: &[Value], issues: &[Value]) -> &'static str {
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
pub(crate) struct Report {
    pub(crate) flags: Vec<Value>,
    pub(crate) issues: Vec<Value>,
    pub(crate) metrics: serde_json::Map<String, Value>,
}
impl Report {
    pub(crate) fn add(
        &mut self,
        flag: &str,
        key: &str,
        hit: &str,
        pos: Option<usize>,
        extra: Value,
    ) {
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
    pub(crate) fn put(&mut self, k: &str, v: Value) {
        self.metrics.insert(k.to_owned(), v);
    }
    pub(crate) fn patch(self) -> Value {
        json!({"flags":self.flags,"issues":self.issues,"metrics":self.metrics})
    }
}
pub(crate) fn pos(s: &str, b: usize) -> usize {
    cp(&s[..b])
}
pub(crate) fn issue(r: &mut Report, k: &str, hit: &str, p: Option<usize>) {
    r.add(k, k, hit, p, Value::Null);
}
pub(crate) fn n(v: &Value, k: &str) -> i64 {
    v[k].as_i64().unwrap_or(0)
}
