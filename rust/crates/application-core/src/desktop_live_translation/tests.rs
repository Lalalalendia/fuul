//! Stage a completed recorded result to exercise the real local-only recovery path.
use super::guard;
use crate::database_translation::DatabaseChapterJob;
use fuul_storage_core::project_store::{
    fixture_write::{ChapterIdentity, FixtureWriteSession},
    ProjectGlossary,
};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::{fs, path::PathBuf};

#[tokio::test]
#[ignore = "requires a Python-created disposable live batch fixture"]
async fn stage_recorded_recovery() {
    let root = PathBuf::from(std::env::var_os("FUUL_LIVE_RECOVERY_FIXTURE").unwrap());
    let bytes = fs::read(root.join(".fuul-translation-live-batch.json")).unwrap();
    let digest = format!("{:x}", Sha256::digest(&bytes));
    let manifest: Value = serde_json::from_slice(&bytes).unwrap();
    let partial = std::env::var_os("FUUL_STAGE_PARTIAL").is_some();
    let key = ChapterIdentity {
        account: manifest["account"].as_i64().unwrap(),
        project: manifest["project"].as_i64().unwrap(),
        source: manifest["source"].as_i64().unwrap(),
        chapter: if partial { 2 } else { 1 },
    };
    let writer = FixtureWriteSession::open(&root, "2026-12-13T00:00:00Z").unwrap();
    let name = if partial {
        "recovery-partial"
    } else {
        "recovery-recorded"
    };
    let job = DatabaseChapterJob::prepare(&writer, key, name).unwrap();
    let reviewed = &manifest["chapters"][if partial { 1 } else { 0 }];
    assert_eq!(job.revision_binding(), reviewed["database_revision"]);
    let snapshot = ProjectGlossary::load(
        &root.join("projects.sqlite3"),
        [key.account, key.project, key.source, key.chapter],
    )
    .unwrap();
    let compiled = job.project_glossary(&snapshot).unwrap();
    guard::glossary_receipt(job.workspace(), &compiled.receipt).unwrap();
    guard::record(
        &root,
        key,
        &job,
        manifest["model_id"].as_str().unwrap(),
        Some(&digest),
    )
    .unwrap();
    let mut fixture: Value =
        serde_json::from_slice(&fs::read(root.join(".fuul-translation-replay.json")).unwrap())
            .unwrap();
    if partial {
        let chapter = &manifest["chapters"][1];
        for field in ["chapter_index", "source_hash", "xhtml_sha256"] {
            fixture[field] = chapter[field].clone();
        }
        fixture["segments"].as_array_mut().unwrap().pop().unwrap();
    }
    let receipt = job.replay_fixture(&fixture, 100.0).await.unwrap();
    assert_eq!(
        receipt["status"],
        if partial { "DEFERRED" } else { "COMPLETED" }
    );
    job.save_checkpoint().unwrap();
    guard::outcome(job.workspace(), &receipt).unwrap();
}
