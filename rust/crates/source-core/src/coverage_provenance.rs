//! Document-scoped provenance and legacy normalization.
use crate::{
    book_text::Result,
    chapter_context::{field, sha, string},
    coverage_model::{covered, default, id, Coverage},
};
use serde_json::{json, Value};
use std::collections::HashMap;

fn segment_identity(document: &str, ids: &[String]) -> String {
    let mut identity = document.to_owned();
    for id in ids {
        identity.push('\0');
        identity.push_str(id);
    }
    sha(&identity)[..20].to_owned()
}
pub fn provenance(c: &Coverage, document: &str, ids: Option<&[Value]>) -> Result<Vec<Value>> {
    if document.is_empty() {
        return Ok(Vec::new());
    }
    if ids.is_some_and(|ids| ids.len() != c.atoms.len()) {
        return Err("source_unit_ids must cover atoms 1:1".into());
    }
    let by_id = c
        .atoms
        .iter()
        .map(|a| (id(a), a))
        .collect::<HashMap<_, _>>();
    let source_ids = c
        .atoms
        .iter()
        .enumerate()
        .map(|(i, a)| {
            (
                id(a),
                ids.map(|v| string(&v[i]))
                    .unwrap_or_else(|| default(a, "source_unit_id", &format!("{document}:{i:06}"))),
            )
        })
        .collect::<HashMap<_, _>>();
    let mut out = Vec::new();
    for s in &c.segments {
        let covers = covered(s);
        let source_ids_for_segment = covers
            .iter()
            .map(|a| {
                source_ids
                    .get(a)
                    .cloned()
                    .ok_or("provenance atom outside scope")
            })
            .collect::<std::result::Result<Vec<_>, _>>()?;
        let hash = segment_identity(document, &source_ids_for_segment);
        let slot = format!("TGT_SEG_{hash}");
        let fragment = format!("TFR_SEG_{hash}");
        let kind = if covers.len() > 1 { "MERGED" } else { "EXACT" };
        for (i, a) in covers.iter().enumerate() {
            let atom = by_id.get(a).ok_or("missing source atom")?;
            out.push(json!({"source_unit_id":source_ids[a],"target_slot_id":slot,"target_fragment_id":fragment,"source_text":field(atom,"source_text"),"translated_text":field(s,"translation"),"alignment_kind":kind,"origin":field(s,"origin"),"source_hash_short":"","target_dom_path":format!("{fragment}:{}",field(atom,"render_domain_id")),"part_index":i,"part_count":covers.len(),"marker_repair":{"kind":"explicit_coverage","changed":false,"runs":[]}}));
        }
    }
    Ok(out)
}
pub fn normalize_provenance(items: &[Value], document: &str) -> Result<Vec<Value>> {
    if items.is_empty() || document.is_empty() {
        return Ok(items.to_vec());
    }
    let mut groups: Vec<Vec<Value>> = Vec::new();
    let mut current: Vec<Value> = Vec::new();
    for item in items {
        let part = item["part_index"].as_i64().unwrap_or(0);
        let count = item["part_count"].as_i64().unwrap_or(1).max(1);
        let same = !current.is_empty()
            && part == current.len() as i64
            && count == current[0]["part_count"].as_i64().unwrap_or(1)
            && ["target_fragment_id", "target_slot_id", "translated_text"]
                .iter()
                .all(|k| item[*k] == current[0][*k]);
        if !current.is_empty() && !same {
            groups.push(std::mem::take(&mut current));
        }
        current.push(item.clone());
    }
    if !current.is_empty() {
        groups.push(current);
    }
    let mut out = Vec::new();
    for group in groups {
        let ids = group
            .iter()
            .map(|a| field(a, "source_unit_id"))
            .collect::<Vec<_>>();
        if ids.iter().any(|s| s.is_empty()) {
            return Err("empty source_unit_id in provenance".into());
        }
        let hash = segment_identity(document, &ids);
        let slot = format!("TGT_SEG_{hash}");
        let fragment = format!("TFR_SEG_{hash}");
        for mut item in group {
            let path = field(&item, "target_dom_path");
            let path = if path.starts_with("TFR_SEG_") || path.starts_with("TFR_LEGACY_") {
                path.split_once(':').map(|x| x.1).unwrap_or(&path)
            } else {
                &path
            };
            item["target_slot_id"] = json!(slot);
            item["target_fragment_id"] = json!(fragment);
            item["target_dom_path"] = json!(if path.is_empty() {
                fragment.clone()
            } else {
                format!("{fragment}:{path}")
            });
            out.push(item);
        }
    }
    Ok(out)
}
