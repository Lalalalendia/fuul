//! Actual primary worker through an injected recorded provider response.
use super::{run, Recorded};
use crate::{
    database_translation::{DatabaseChapterJob, DatabasePrimarySettings},
    Request, Session,
};
use fuul_provider_core::{network::Config, transport::Cancellation};
use fuul_source_core::{chapter_pipeline, epub_import, translation_atoms};
use serde_json::{json, Value};

pub(super) async fn complete(job: &DatabaseChapterJob, name: &str) -> Value {
    let source =
        epub_import::read_original_chapter(&job.workspace().join("source.epub"), job.chapter())
            .unwrap();
    let prepared = chapter_pipeline::prepare(&source, job.chapter(), name).unwrap();
    // The full legacy XHTML contains both head/title and body/h1.
    // Bind each recorded answer to its original domain text instead of
    // assuming the simplified body-only fixture has the same atom count.
    let atoms = prepared["atoms"].as_array().unwrap();
    let rows = translation_atoms::domain_rows(atoms);
    assert_eq!(rows.len(), 4);
    let mut titles = 0;
    let mut paragraphs = [0; 2];
    let raw = rows
        .iter()
        .map(|row| {
            let text = row[1]
                .as_array()
                .unwrap()
                .iter()
                .map(|id| {
                    atoms
                        .iter()
                        .find(|atom| atom["atom_id"] == *id)
                        .unwrap()["source_text"]
                        .as_str()
                        .unwrap()
                })
                .collect::<Vec<_>>()
                .join("");
            let translated = match text.trim() {
                "第一章" => {
                    titles += 1;
                    "Глава первая"
                }
                "原文第一段。" => {
                    paragraphs[0] += 1;
                    "Герой вошёл в комнату."
                }
                "原文第二段。" => {
                    paragraphs[1] += 1;
                    "За окном наступил вечер."
                }
                other => panic!("unexpected source domain: {other:?}"),
            };
            json!({"job_id":name,"covers":row[1],"translation":translated}).to_string()
        })
        .collect::<Vec<_>>()
        .join("\n");
    assert_eq!((titles, paragraphs), (2, [1, 1]));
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
    let result = run(&lease, job.queue(), input, &mut recorded)
        .await
        .unwrap();
    assert_eq!(result["status"], "COMPLETED");
    result
}
