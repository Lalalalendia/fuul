//! Exact missing-only review binding and immutable transport evidence.
use super::super::{
    missing,
    recovery::{PreparedMissing, RecoveryScope},
};
use fuul_storage_core::Result;
use serde::Deserialize;
use serde_json::{json, Value};

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RepairApproval {
    consent: String,
    pub key_sha256: String,
    pack_sha256: String,
    coverage_sha256: String,
}

impl RepairApproval {
    pub fn validate(&self, review: &Value) -> Result<()> {
        if self.consent != "SEND_REVIEWED_MISSING_ONCE"
            || review["status"] != "REVIEW_READY"
            || review["pack_sha256"] != self.pack_sha256
            || review["coverage_sha256"] != self.coverage_sha256
            || self.key_sha256.len() != 64
            || !self.key_sha256.bytes().all(|b| b.is_ascii_hexdigit())
        {
            return Err("missing-only repair approval changed or invalid".into());
        }
        Ok(())
    }
}

pub(super) fn intent(
    prepared: &PreparedMissing,
    scope: &RecoveryScope<'_>,
    key: &str,
) -> Result<Value> {
    Ok(json!({
        "status":"HOLD_BEFORE_REPAIR_PROVIDER","review":scope.review,
        "chapter_index":scope.key.chapter,"model_id":scope.model,"key_sha256":key,
        "pack_sha256":missing::digest(prepared.require_pack()?),
        "coverage_sha256":prepared.coverage_sha256
    }))
}
