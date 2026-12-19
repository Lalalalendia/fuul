//! Read-only binding of a retained Gemini batch to the durable native queue.
//! Do not expose the manifest's prompts, keys, or text in the queue status.
use super::model::QueueRequest;
use crate::Result;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{fs, io::Read, path::Path};

const MANIFEST: &str = ".fuul-translation-live-batch.json";
const MAX_BYTES: u64 = 1024 * 1024;

fn retained(db: &Path) -> Result<Option<Vec<u8>>> {
    let root = db.parent().ok_or("missing queue profile")?.canonicalize()?;
    let path = root.join(MANIFEST);
    let meta = match fs::symlink_metadata(&path) {
        Ok(meta) => meta,
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => return Ok(None),
        Err(error) => return Err(error.into()),
    };
    if !meta.is_file()
        || meta.file_type().is_symlink()
        || path.canonicalize()? != path
        || meta.len() > MAX_BYTES
    {
        return Err("invalid retained batch path".into());
    }
    let mut bytes = Vec::new();
    fs::File::open(&path)?
        .take(MAX_BYTES + 1)
        .read_to_end(&mut bytes)?;
    if bytes.is_empty() || bytes.len() as u64 > MAX_BYTES {
        return Err("invalid retained batch size".into());
    }
    Ok(Some(bytes))
}

/// Queue admission fails closed while any retained provider batch exists.
/// Recovery and read-only history remain available through their own paths.
pub fn require_no_retained_batch(db: &Path) -> Result<()> {
    if retained(db)?.is_some() {
        return Err("resolve the retained Gemini batch before changing the queue".into());
    }
    Ok(())
}

fn indexes(manifest: &Value) -> Result<Vec<i64>> {
    let rows = manifest["chapters"]
        .as_array()
        .filter(|rows| (1..=32).contains(&rows.len()))
        .ok_or("invalid retained chapter count")?;
    let indexes = rows
        .iter()
        .map(|row| row["chapter_index"].as_i64().ok_or("invalid chapter index"))
        .collect::<std::result::Result<Vec<_>, _>>()?;
    if indexes[0] <= 0 || indexes.windows(2).any(|pair| pair[0] >= pair[1]) {
        return Err("retained chapter order changed".into());
    }
    Ok(indexes)
}

fn bind(review: &Value, manifest: &Value, digest: &str) -> Result<Value> {
    let request: QueueRequest = serde_json::from_value(review["request"].clone())?;
    request.validate()?;
    if manifest["consent"] != "SEND_SELECTED_BATCH_TO_GEMINI_ONCE"
        || manifest["account"] != request.account
        || !manifest["workers"]
            .as_u64()
            .is_some_and(|n| (1..=8).contains(&n))
    {
        return Err("retained batch belongs to another account or is invalid".into());
    }
    let reviews = review["books"]
        .as_array()
        .filter(|rows| rows.len() == request.books.len())
        .ok_or("queue book review unavailable")?;
    let chapters = indexes(manifest)?;
    for (book, row) in request.books.iter().zip(reviews) {
        if row["project"] != book.project || row["source"] != book.source {
            return Err("queue book review changed".into());
        }
        if manifest["project"] == book.project && manifest["source"] == book.source {
            if chapters
                .iter()
                .any(|id| *id < book.first || *id > book.last)
            {
                return Err("retained batch exceeds approved queue range".into());
            }
            return Ok(json!({
                "status":"RECOVERY_REVIEW","account":request.account,"project":book.project,
                "source":book.source,"sha256":digest,"chapters":chapters
            }));
        }
        // A completed earlier book may still have a retained batch to close,
        // but never jump past the first unfinished book.
        if row["phase"] != "complete" {
            break;
        }
    }
    Err("retained batch outside the first unfinished or earlier completed book".into())
}

pub(super) fn inspect(db: &Path, review: &Value) -> Value {
    let result = (|| -> Result<Value> {
        let Some(bytes) = retained(db)? else {
            return Ok(Value::Null);
        };
        let manifest: Value = serde_json::from_slice(&bytes)?;
        let digest = format!("{:x}", Sha256::digest(&bytes));
        bind(review, &manifest, &digest)
    })();
    result.unwrap_or_else(|_| {
        json!({"status":"BLOCKED","reason":"Retained Gemini batch is not bound to this queue; use scoped recovery in the project card"})
    })
}

#[cfg(test)]
mod tests {
    use super::bind;
    use serde_json::json;

    #[test]
    fn exact_range_owner_and_first_unfinished_book() {
        let mut review = json!({"request":{"account":1,"books":[
            {"project":2,"source":3,"first":5,"last":8,"paid":true,"delayed":false,"delay_seconds":0.5},
            {"project":4,"source":6,"first":9,"last":12,"paid":true,"delayed":false,"delay_seconds":0.5}
        ]},"books":[{"project":2,"source":3,"phase":"translation"},
            {"project":4,"source":6,"phase":"translation"}]});
        let mut manifest = json!({"consent":"SEND_SELECTED_BATCH_TO_GEMINI_ONCE","account":1,
            "project":2,"source":3,"workers":1,"custom_prompt":"not returned",
            "chapters":[{"chapter_index":5},{"chapter_index":8}]});
        let binding = bind(&review, &manifest, "hash").unwrap();
        assert_eq!(binding["chapters"], json!([5, 8]));
        assert!(!binding.to_string().contains("not returned"));
        manifest["chapters"][1]["chapter_index"] = json!(9);
        assert!(bind(&review, &manifest, "hash").is_err());
        manifest["project"] = json!(4);
        manifest["source"] = json!(6);
        manifest["chapters"] = json!([{"chapter_index":9}]);
        assert!(bind(&review, &manifest, "hash").is_err());
        review["books"][0]["phase"] = json!("complete");
        assert!(bind(&review, &manifest, "hash").is_ok());
        manifest["account"] = json!(2);
        assert!(bind(&review, &manifest, "hash").is_err());
    }
}
