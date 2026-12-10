use super::Fixture;
use fuul_storage_core::quality_store::QualityStore;
use serde_json::json;

pub(in super::super) fn seed_repair(f: &Fixture) -> (i64, String) {
    let mut store = QualityStore::open(&f.0).unwrap();
    let revision = store.revisions("OEBPS/one.xhtml").unwrap()[0]["revision_id"]
        .as_i64()
        .unwrap();
    let snapshot = store.audit_snapshot(revision).unwrap().unwrap();
    let edge = &snapshot.provenance()[0];
    let slot = edge["target_slot_id"].as_str().unwrap().to_owned();
    store.persist_semantic_audit(revision,&json!({"completed":true,"findings":[{
        "code":"SEMANTIC_ROLE_SWAP","severity":"high","message":"Обратное направление движения",
        "source_unit_id":edge["source_unit_id"],"repair_allowed":true,
        "evidence":{"finding_key":"SF_direction","target_slot_id":slot,"source_excerpt":"走进",
            "translation_excerpt":"вышел","confidence":0.99,"uncertain":false,
            "repair_allowed":true,"effective_evidence_basis":"SOURCE_EXPLICIT"}
    }]}),3.0).unwrap();
    (revision, slot)
}
