//! Extract only successful local registrations, including the successful
//! subset of a batch whose failed remainder was subsequently requeued.
use serde_json::Value;

pub(super) struct Registration<'a> {
    pub chapter: &'a str,
    pub revision: i64,
}

fn entry<'a>(path: &'a Value, result: &'a Value) -> Option<Registration<'a>> {
    if result["status"] != "COMPLETED" {
        return None;
    }
    Some(Registration {
        chapter: path.as_str().filter(|p| !p.is_empty())?,
        revision: result["revision_id"].as_i64().filter(|id| *id > 0)?,
    })
}

pub(super) fn collect<'a>(payload: &'a Value, result: &'a Value) -> Vec<Registration<'a>> {
    let result = result.get("processor_result").unwrap_or(result);
    match result["status"].as_str() {
        Some("COMPLETED") if payload[0] == "epub" => {
            entry(&payload[2], result).into_iter().collect()
        }
        Some("BATCH_SETTLED") if payload[0] == "epub_batch" => result["registered"]
            .as_array()
            .into_iter()
            .flatten()
            .filter_map(|row| entry(&row["path"], &row["result"]))
            .collect(),
        _ => Vec::new(),
    }
}
