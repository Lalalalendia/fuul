//! Materialize disjoint missing/render debt scopes from a saved primary
//! coverage result. The full structural-window coalescer and residual
//! completeness planner are separate original Python operations.
use crate::{
    book_text::Result,
    chapter_context::{field, list, sha, string},
};
use serde_json::{json, Value};
use std::collections::HashSet;

mod context;
mod scope;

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

/// Only exact, nonoverlapping materialized scopes are admitted. Failure
/// leaves the paid primary coverage in a resumable checkpoint.
pub fn materialize(parent: &str, chapter: &str, result: &Value) -> Result<Vec<Value>> {
    let scope = Scope::new(result)?;
    let jobs = jobs(&scope, list(&result["debts"]))?;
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
