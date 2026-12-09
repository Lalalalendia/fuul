//! Source-owned structural and completeness debt planning.
use crate::{
    book_text::Result,
    chapter_context::{field, list, sha, string},
};
use serde_json::{json, Value};
use std::collections::HashSet;

mod cluster;
mod context;
mod detect;
mod scope;
mod stabilize;

use scope::Scope;

struct Job<'a> {
    raw: &'a Value,
    ids: Vec<String>,
    kind: String,
}

fn jobs<'a>(scope: &Scope<'_>, raw: &'a [Value]) -> Result<Vec<Job<'a>>> {
    let mut jobs = Vec::new();
    let mut seen = HashSet::new();
    let mut occupied = HashSet::new();
    for debt in raw {
        let kind = field(debt, "debt_kind");
        if !matches!(kind.as_str(), "missing" | "alignment" | "completeness") {
            return Err("unsupported debt kind".into());
        }
        let ids = scope.ids(debt)?;
        if !seen.insert((kind.clone(), ids.clone())) {
            continue;
        }
        if ids.iter().any(|id| !occupied.insert(id.clone())) {
            return Err("overlapping primary debts require original window planner".into());
        }
        if scope.values(&ids, "source_text") != list(&debt["source_texts"]) {
            return Err("primary debt source mismatch".into());
        }
        jobs.push(Job {
            raw: debt,
            ids,
            kind,
        });
    }
    jobs.sort_by_key(|job| scope.positions[&job.ids[0]]);
    Ok(jobs)
}

/// Detect debt before rendering final HTML. Raw render and missing rows
/// remain available to the original offline pipeline tests.
pub fn detect_debts(coverage: &Value, raw: &[Value]) -> Result<Vec<Value>> {
    let result = json!({"coverage":coverage,"debts":raw});
    let scope = Scope::new(&result)?;
    detect::collect(&result,&scope)
}

/// Materialize already detected debts, preserving exact source ownership.
pub fn materialize(parent: &str, chapter: &str, result: &Value) -> Result<Vec<Value>> {
    let scope = Scope::new(result)?;
    let raw = list(&result["debts"]);
    let structural = raw.iter().filter(|d| matches!(d["debt_kind"].as_str(),Some("missing" | "alignment"))).count();
    let mut planned = if structural > 1 { cluster::coalesce(&scope,raw.to_vec())? } else { raw.to_vec() };
    if planned.len() == 1 {
        stabilize::expand(&scope,&mut planned[0])?;
    }
    let jobs = jobs(&scope, &planned)?;
    let occupied = jobs
        .iter()
        .flat_map(|job| job.ids.iter().cloned())
        .collect::<HashSet<_>>();
    let job_id = field(&result["coverage"], "job_id");
    let mut out = Vec::new();
    for job in jobs {
        if job.raw["job_id"] != job_id {
            return Err("primary debt job mismatch".into());
        }
        let own = job.ids.iter().cloned().collect::<HashSet<_>>();
        // Never allow a local repair to cut an already accepted segment.
        if job
            .ids
            .iter()
            .filter_map(|id| scope.segments.get(id))
            .any(|seg| {
                list(&seg["covers"])
                    .iter()
                    .any(|id| !own.contains(&string(id)))
            })
        {
            return Err("crossing primary debt requires original window planner".into());
        }
        let source = scope.values(&job.ids, "source_text");
        let text = field(job.raw, "current_translation");
        let mut payload = json!({"debt_kind":job.kind,"atom_ids":job.ids,
            "source_texts":source,"render_domain_ids":scope.values(&job.ids,"render_domain_id"),
            "source_lengths":source.iter().map(|v| string(v).chars().count()).collect::<Vec<_>>(),
            "current_translation":text,"current_translation_length":text.chars().count(),
            "segment_origins":job.ids.iter().map(|id| scope.segments.get(id)
                .map_or_else(|| "missing".to_owned(), |segment| field(segment,"origin"))).collect::<Vec<_>>(),
            "reason":field(job.raw,"reason"),"root_request_id":Value::Null});
        for key in ["phase_shift_window","completeness_stabilization"] {
            if let Some(value) = job.raw.get(key) {
                payload[key] = value.clone();
            }
        }
        context::attach(&scope, &job.ids, &occupied, &job.kind, &mut payload)?;
        let identity = sha(&format!(
            "{parent}\0{job_id}\0{}\0{}",
            job.kind,
            job.ids.join("\0")
        ));
        out.push(
            json!({"debt_id":identity,"debt_kind":job.kind,"job_id":job_id,
            "chapter_path":chapter,"payload":payload}),
        );
    }
    Ok(out)
}
