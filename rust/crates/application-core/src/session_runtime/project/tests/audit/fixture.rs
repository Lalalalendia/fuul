use super::super::super::ProjectDriver;
use super::super::Fixture;
use crate::{
    semantic_audit::Sender,
    types::{Execution, Request, Result},
    KeyLease,
};
use fuul_provider_core::transport::Attempt;
use fuul_storage_core::{epub_project::BatchPublication, queue::Queue};
use serde_json::{json, Value};
use std::path::Path;

pub(super) struct Recorded {
    pub(super) calls: usize,
    pub(super) mutate: Option<std::path::PathBuf>,
}

impl Sender for Recorded {
    async fn send(&mut self, lease: &KeyLease<'_>, request: Request<'_>) -> Result<Execution> {
        assert_eq!(request.role, "semantic_audit");
        assert_eq!(request.settings["stream"], false);
        assert!(request.settings["prompt"]
            .as_str()
            .unwrap()
            .contains("CANON_AUTHORITY"));
        lease
            .execute_with(request, |_| {
                self.calls += 1;
                if let Some(path) = self.mutate.take() {
                    std::fs::write(path, "<body><p>Другая редакция.</p></body>").unwrap();
                }
                async {
                    Ok(Attempt {
                        http_status: Some(200),
                        auth_verified: true,
                        outcome: json!({"status":"ok","text":"{\"findings\":[]}"}),
                    })
                }
            })
            .await
    }
}

pub(super) fn registered(f: &Fixture, driver: &ProjectDriver, queue: &Queue) -> (Value, Value) {
    let owned = queue.finalization_view("batch", "old").unwrap().unwrap();
    let context = driver.bindings().unwrap();
    let ids = ["done-a".to_string(), "done-b".to_string()];
    let result = queue
        .publish_paid_batch(
            &owned,
            BatchPublication {
                project: &f.0,
                output_directory: Path::new("translated"),
                suffix: "_ru.xhtml",
                provider: Some("Gemini"),
                overwrite: false,
                now: 2.0,
                completed_ids: &ids,
            },
            &context,
        )
        .unwrap()
        .unwrap();
    assert_eq!(result["status"], "BATCH_SETTLED");
    assert_eq!(result["registered"].as_array().unwrap().len(), 2);
    (owned.payload().clone(), result)
}

pub(super) fn driver(f: &Fixture) -> ProjectDriver {
    let mut settings = f.settings();
    settings.allow_provider = true;
    ProjectDriver::new(&f.config(), settings).unwrap()
}
