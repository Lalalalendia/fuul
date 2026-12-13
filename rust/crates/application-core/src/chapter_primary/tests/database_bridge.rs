//! Run against a Python-created disposable database, not an actual account.
use super::{run, Recorded};
use crate::{
    database_translation::{DatabaseChapterJob, DatabasePrimarySettings},
    Request, Session,
};
use fuul_provider_core::{network::Config, transport::Cancellation};
use fuul_source_core::{chapter_pipeline, epub_import, translation_atoms};
use fuul_storage_core::project_store::{
    desktop_read::chapter_view,
    fixture_write::{ChapterIdentity, FixtureWriteSession},
};
use serde_json::{json, Value};
use std::{fs, path::PathBuf};

fn identity(expected: &Value, chapter: i64) -> ChapterIdentity {
    ChapterIdentity {
        account: expected["account"].as_i64().unwrap(),
        project: expected["project"].as_i64().unwrap(),
        source: expected["source"].as_i64().unwrap(),
        chapter,
    }
}

async fn complete(job: &DatabaseChapterJob, name: &str) -> Value {
    let source = epub_import::read_original_chapter(
        &job.workspace().join("source.epub"),
        job.chapter(),
    )
    .unwrap();
    let prepared = chapter_pipeline::prepare(&source, job.chapter(), name).unwrap();
    let atoms = translation_atoms::domain_rows(prepared["atoms"].as_array().unwrap());
    assert_eq!(atoms.len(), 3);
    let raw = atoms
        .iter()
        .enumerate()
        .map(|(i, row)| {
            json!({"job_id":name,"covers":row[1],"translation":
                ["Глава первая","Герой вошёл в комнату.","За окном наступил вечер."][i]})
            .to_string()
        })
        .collect::<Vec<_>>()
        .join("\n");
    let session = Session::open(
        json!({"models":{"test":{"id":"m","rpd":4,"rpm":0,"max_output_tokens":8192,"min_thinking_budget":false}}}),
        &json!({}),
        vec!["synthetic-key".into()],
        &job.workspace().join("rpd.sqlite3"),
        Config::new(2, 0.0),
    )
    .unwrap();
    let lease = session.lease_key().unwrap().unwrap();
    let cancel = Cancellation::default();
    let drain = Cancellation::default();
    let settings = json!({"stream":false});
    let input = job.primary_input(DatabasePrimarySettings {
        request: Request {
            model_id: "m",
            settings: &settings,
            role: "translation",
            cancel: &cancel,
            drain: &drain,
        },
        custom_prompt: "Литературный стиль",
        glossary_context: "",
        glossary: &[],
        now: 100.0,
    });
    let mut recorded = Recorded(Some(json!({"status":"ok","text":raw})));
    let result = run(&lease, job.queue(), input, &mut recorded).await.unwrap();
    assert_eq!(result["status"], "COMPLETED");
    result
}

#[tokio::test]
#[ignore = "requires a frozen Python-created disposable database"]
async fn database_epub_translation_and_guarded_import() {
    let root = PathBuf::from(std::env::var_os("FUUL_DB_TRANSLATION_FIXTURE").unwrap());
    let expected: Value =
        serde_json::from_slice(&fs::read(root.join("expected.json")).unwrap()).unwrap();
    let mut writer = FixtureWriteSession::open(&root, "2026-12-13T00:00:00Z").unwrap();
    let key = identity(&expected, 1);
    let mut foreign = key;
    foreign.account += 1000;
    assert!(writer.translation_source(foreign).is_err());
    assert!(writer.translation_source(identity(&expected, 3)).is_err());

    let job = DatabaseChapterJob::prepare(&writer, key, "db-one").unwrap();
    assert_eq!(job.source_hash(), expected["source_hash"].as_str().unwrap());
    assert_eq!(
        epub_import::read_original_chapter(&job.workspace().join("source.epub"), job.chapter())
            .unwrap(),
        expected["xhtml"].as_str().unwrap()
    );
    let receipt = complete(&job, "db-one").await;
    let mut wrong = receipt.clone();
    wrong["relative_path"] = json!("foreign.xhtml");
    assert!(job.commit(&mut writer, &wrong).is_err());
    assert_eq!(
        job.commit(&mut writer, &receipt).unwrap()["status"],
        "DATABASE_SAVED"
    );
    assert!(job.commit(&mut writer, &receipt).is_err());

    let stale_key = identity(&expected, 2);
    let stale = DatabaseChapterJob::prepare(&writer, stale_key, "db-stale").unwrap();
    let receipt = complete(&stale, "db-stale").await;
    let loaded = chapter_view::source_snapshot(
        &root.join("projects.sqlite3"),
        stale_key.account,
        stale_key.project,
        stale_key.source,
        stale_key.chapter,
    )
    .unwrap();
    writer
        .edit_source(
            stale_key.account,
            stale_key.project,
            stale_key.source,
            stale_key.chapter,
            loaded["revision"].as_str().unwrap(),
            "changed source",
        )
        .unwrap();
    assert!(stale.commit(&mut writer, &receipt).is_err());
    println!("PASS database EPUB translation: original mapping, accepted revision, guarded import and stale refusal");
}
