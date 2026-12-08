//! Exact checkpoint scope validation and controlled job rebind.
use crate::{
    book_text::Result,
    chapter_context::{field, list, sha},
    coverage_model::{covered, default, id, position, segment, strings, validate_atoms, Coverage},
};
use serde_json::{json, Value};
use std::collections::HashSet;

fn identity(atom: &Value, job: bool) -> Value {
    let mut out = json!({"atom_id":id(atom),"source_hash":sha(&field(atom,"source_text")),"order":position(atom),"chapter_id":field(atom,"chapter_id"),"render_domain_id":field(atom,"render_domain_id"),"source_unit_id":atom["source_unit_id"]});
    if job {
        out["job_id"] = json!(field(atom, "job_id"));
    }
    out
}
pub fn assert_scope(c: &Coverage, expected: &[Value]) -> Result<()> {
    let job = expected
        .first()
        .map(|a| field(a, "job_id"))
        .unwrap_or_else(|| c.job.clone());
    validate_atoms(expected, &job)?;
    if c.job != job
        || c.atoms
            .iter()
            .map(|a| identity(a, true))
            .collect::<Vec<_>>()
            != expected
                .iter()
                .map(|a| identity(a, true))
                .collect::<Vec<_>>()
        || c.segments.iter().any(|s| field(s, "job_id") != job)
    {
        return Err("INTERNAL_SCOPE_MISMATCH: coverage source/job scope".into());
    }
    Ok(())
}
pub fn rebind(c: &Coverage, expected: &[Value]) -> Result<Coverage> {
    if c.atoms
        .iter()
        .map(|a| identity(a, false))
        .collect::<Vec<_>>()
        != expected
            .iter()
            .map(|a| identity(a, false))
            .collect::<Vec<_>>()
    {
        return Err("INTERNAL_SCOPE_MISMATCH: provider coverage provenance".into());
    }
    let mut out = c.clone();
    out.job = expected
        .first()
        .map(|a| field(a, "job_id"))
        .unwrap_or_else(|| c.job.clone());
    out.atoms = expected.to_vec();
    for s in &mut out.segments {
        s["job_id"] = json!(out.job);
    }
    assert_scope(&out, expected)?;
    Ok(out)
}
fn atom_scope(atoms: &[Value]) -> Vec<Value> {
    atoms.iter().map(|a|json!({"atom_id":id(a),"source_hash":&sha(&field(a,"source_text"))[..16],"render_domain_id":field(a,"render_domain_id"),"source_unit_id":a["source_unit_id"]})).collect()
}
fn scope_hash(scope: &[Value]) -> String {
    sha(&json!(scope).to_string())
}
pub fn checkpoint(c: &Coverage) -> Value {
    let scope = atom_scope(&c.atoms);
    json!({"job_id":c.job,"atom_scope":scope,"scope_hash":scope_hash(&scope),"segments":c.segments,"missing_atom_ids":c.missing,"legacy_empty_atom_ids":c.legacy_empty})
}
pub fn restore(payload: &Value, atoms: &[Value]) -> Result<Coverage> {
    let expected = atom_scope(atoms);
    let expected_ids = atoms.iter().map(id).collect::<HashSet<_>>();
    if let Some(scope) = payload["atom_scope"].as_array() {
        let stored = field(payload, "scope_hash");
        if *scope != expected || (!stored.is_empty() && stored != scope_hash(scope)) {
            return Err("coverage checkpoint atom scope mismatch".into());
        }
    } else {
        let declared = list(&payload["segments"])
            .iter()
            .filter(|s| s.is_object())
            .flat_map(covered)
            .chain(strings(&payload["missing_atom_ids"]))
            .chain(strings(&payload["legacy_empty_atom_ids"]))
            .collect::<HashSet<_>>();
        if !declared.is_empty() && declared != expected_ids {
            return Err("legacy checkpoint atom universe mismatch".into());
        }
    }
    let job = default(
        payload,
        "job_id",
        &atoms
            .first()
            .map(|a| field(a, "job_id"))
            .unwrap_or_else(|| "j0".into()),
    );
    validate_atoms(atoms, &job)?;
    let mut c = Coverage::new(&job, atoms);
    let mut seen = HashSet::new();
    for s in list(&payload["segments"]).iter().filter(|s| s.is_object()) {
        let ids = covered(s);
        let owner = default(s, "job_id", &job);
        // Additional corruption guard: overlapping/empty segments cannot
        // constitute the promised exactly-once source coverage.
        if owner != job
            || ids.is_empty()
            || ids
                .iter()
                .any(|a| !expected_ids.contains(a) || !seen.insert(a.clone()))
        {
            return Err("checkpoint segment outside scope or overlapping".into());
        }
        c.segments.push(segment(
            &owner,
            &field(s, "segment_id"),
            &ids,
            &field(s, "translation"),
            &default(s, "origin", "translation"),
        ));
    }
    c.legacy_empty = strings(&payload["legacy_empty_atom_ids"]);
    c.update_missing();
    Ok(c)
}
