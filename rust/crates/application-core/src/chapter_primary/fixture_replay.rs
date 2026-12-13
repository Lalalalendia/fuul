//! Recorded transport is deliberately confined to a DatabaseChapterJob,
//! which can only be constructed by a disposable fixture writer.
use super::{run_checkpointed, Sender};
use crate::{
    database_translation::{DatabaseChapterJob, DatabasePrimarySettings},
    session::{KeyLease, Session},
    types::{Execution, Request, Result as WorkerResult},
};
use fuul_provider_core::{
    network::Config,
    transport::{Attempt, Cancellation},
};
use fuul_storage_core::Result;
use serde_json::{json, Value};

struct Recorded(Option<String>);

impl Sender for Recorded {
    async fn send(
        &mut self,
        lease: &KeyLease<'_>,
        request: Request<'_>,
    ) -> WorkerResult<Execution> {
        let text = self
            .0
            .take()
            .ok_or(crate::types::Error::InvalidConfiguration)?;
        lease
            .execute_with(request, |_| async move {
                Ok(Attempt {
                    http_status: Some(200),
                    auth_verified: true,
                    outcome: json!({"status":"ok","text":text}),
                })
            })
            .await
    }
}

fn response(job: &DatabaseChapterJob, fixture: &Value) -> Result<String> {
    let (id, xhtml_hash, chapter) = job.fixture_identity();
    if fixture["chapter_index"] != chapter
        || fixture["source_hash"] != job.source_hash()
        || fixture["xhtml_sha256"] != xhtml_hash
    {
        return Err("recorded response belongs to another source revision".into());
    }
    let segments = fixture["segments"]
        .as_array()
        .filter(|rows| !rows.is_empty() && rows.len() <= 256)
        .ok_or("invalid recorded response segments")?;
    let mut raw = Vec::with_capacity(segments.len());
    for row in segments {
        if row["covers"].as_array().is_none_or(Vec::is_empty)
            || row["translation"].as_str().is_none_or(str::is_empty)
        {
            return Err("invalid recorded response segment".into());
        }
        raw.push(
            json!({"job_id":id,"covers":row["covers"],"translation":row["translation"]})
                .to_string(),
        );
    }
    Ok(raw.join("\n"))
}

impl DatabaseChapterJob {
    /// Shared synthetic session for an isolated wave/batch. No saved keys.
    pub fn recorded_session(&self, workers: usize) -> Result<Session> {
        if !(1..=8).contains(&workers) {
            return Err("invalid recorded worker count".into());
        }
        let keys = if workers == 1 {
            vec!["synthetic-key".into()]
        } else {
            (0..workers)
                .map(|i| format!("synthetic-batch-{i}"))
                .collect()
        };
        Ok(Session::open(
            json!({"models":{"test":{"id":"m","rpd":32,"rpm":0,"max_output_tokens":8192,"min_thinking_budget":false}}}),
            &json!({}),
            keys,
            &self.workspace().join("rpd.sqlite3"),
            Config::new(workers, 0.0),
        )?)
    }

    /// Real primary admission, recorded provider transport, durable local
    /// queue checkpoint. This is not permission to use a real Gemini key.
    pub async fn replay_fixture(&self, fixture: &Value, now: f64) -> Result<Value> {
        let session = self.recorded_session(1)?;
        let lease = session.lease_key()?.ok_or("no fixture key lease")?;
        self.replay_fixture_with_lease(fixture, now, &lease).await
    }

    /// Same primary path, but the supervisor owns the exclusive key lease.
    pub async fn replay_fixture_with_lease(
        &self,
        fixture: &Value,
        now: f64,
        lease: &KeyLease<'_>,
    ) -> Result<Value> {
        let text = response(self, fixture)?;
        let cancel = Cancellation::default();
        let drain = Cancellation::default();
        let settings = json!({"stream":false});
        let input = self.primary_input(DatabasePrimarySettings {
            request: Request {
                model_id: "m",
                settings: &settings,
                role: "translation",
                cancel: &cancel,
                drain: &drain,
            },
            custom_prompt: "Recorded fixture",
            glossary_context: "",
            glossary: &[],
            now,
        });
        let result = run_checkpointed(
            lease,
            self.queue(),
            input,
            &mut Recorded(Some(text)),
            Some(&self.workspace().join("primary_coverage.db")),
        )
        .await;
        // A non-complete result may still contain paid recovery coverage.
        self.save_checkpoint()?;
        Ok(result?)
    }
}
