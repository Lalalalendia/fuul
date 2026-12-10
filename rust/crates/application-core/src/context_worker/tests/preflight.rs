use super::fixture::Fixture;
use fuul_storage_core::queue::{
    context_tasks::{ContextBatch, ContextRules},
    Queue,
};
use serde_json::json;

#[test]
fn translation_preflight_uses_saved_context_and_freezes_ledger() {
    let f = Fixture::new();
    let epub = f.epub();
    let glossary = vec![(
        "林月".into(),
        json!({"rus":"Линь Юэ","authority":"required"}),
    )];
    let versions = vec![];
    let authority = json!({"status":"READY"});
    let rules = ContextRules {
        project: &f.0,
        epub: &epub,
        glossary: &glossary,
        versions: &versions,
        authority: &authority,
        advisory_limit: 24,
    };
    let predecessors = json!({"OEBPS/one.xhtml":{},"OEBPS/two.xhtml":{}});
    let translation = Queue::new().unwrap();
    translation
        .add(
            "translate",
            &json!([
                "epub_batch",
                epub,
                ["OEBPS/one.xhtml", "OEBPS/two.xhtml"],
                {}
            ]),
            0,
            0.0,
        )
        .unwrap();
    assert!(translation
        .prepare_translation_preflight(rules, &predecessors, 1.0)
        .is_err());
    let queue = f.queue();
    queue.claim("context").unwrap().unwrap();
    let owned = queue
        .finalization_view("batch", "context")
        .unwrap()
        .unwrap();
    let batch = ContextBatch::capture(&owned, rules).unwrap();
    let raw = r#"{"c0":{"summary":"first","semantic_terms":[{"source":"林月","suggested_ru":"Другое имя","kind":"person","confidence":1}]},"c1":{"summary":"second","semantic_terms":[{"source":"北冥宗","suggested_ru":"Секта Бэймин","kind":"organization","confidence":0.95}]}}"#;
    let retained = queue
        .stage_context_reply(&owned, &batch, &batch.pending().unwrap(), raw, false)
        .unwrap()
        .unwrap();
    assert_eq!(
        queue
            .settle_context_batch(&retained, &batch, 1.0)
            .unwrap()
            .unwrap()["status"],
        "CONTEXT_SETTLED"
    );
    let prepared = translation
        .prepare_translation_preflight(rules, &predecessors, 2.0)
        .unwrap();
    assert_eq!(prepared.ledger["bindings"]["北冥宗"]["rus"], "Секта Бэймин");
    assert!(prepared.ledger["bindings"].get("林月").is_none());
    assert_eq!(prepared.snapshots.as_object().unwrap().len(), 2);
    assert!(translation.has_translation_preflight().unwrap());
    assert!(f.0.join("semantic_session_ledger.json").is_file());
    let snapshot = f.0.join("translation.sqlite");
    translation.save_for_epub(&snapshot, &epub).unwrap();
    let restored = Queue::restore_for_epub(&snapshot, &epub, 3.0).unwrap();
    let replay = restored
        .prepare_translation_preflight(rules, &predecessors, 4.0)
        .unwrap();
    assert_eq!(
        replay.ledger["ledger_fingerprint"],
        prepared.ledger["ledger_fingerprint"]
    );
    let mut stale = predecessors.clone();
    stale["OEBPS/two.xhtml"]["source_hash"] = json!("changed");
    assert!(restored
        .prepare_translation_preflight(rules, &stale, 5.0)
        .is_err());
}
