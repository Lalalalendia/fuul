//! Optional original post-registration semantic QA. Never undo successful
//! translation settlement because the optional auditor was unavailable.
use super::ProjectDriver;
use crate::{
    semantic_audit::{self, AuditRequest, Live, Sender},
    session_runtime::{snapshot::wall_time, worker::WorkerContext},
    types::{Error, Result},
};
use fuul_source_core::quality::semantic;
use fuul_storage_core::epub_project::audit::AuditLocation;
use serde_json::Value;

mod registered;
use registered::Registration;

fn persisted(status: Option<String>) -> &'static str {
    match status.as_deref() {
        Some("accepted") => "accepted",
        Some("rejected") => "rejected",
        Some("review_required") => "review_required",
        Some("audit_unavailable") => "audit_unavailable",
        None => "stale_revision",
        _ => "local_error",
    }
}

impl ProjectDriver {
    pub(super) async fn audit_after_step(
        &self,
        ctx: &WorkerContext<'_>,
        payload: &Value,
        result: &Value,
    ) {
        self.audit_after_step_with(ctx, payload, result, &mut Live(&mut |_| {}))
            .await;
    }

    pub(super) async fn audit_after_step_with(
        &self,
        ctx: &WorkerContext<'_>,
        payload: &Value,
        result: &Value,
        sender: &mut impl Sender,
    ) {
        if !self.settings.semantic_audit_enabled {
            return;
        }
        for item in registered::collect(payload, result) {
            self.assess_registration(ctx, &item, false, sender).await;
        }
    }

    pub(super) async fn continue_audit(
        &self,
        ctx: &WorkerContext<'_>,
        chapter: &str,
        revision: i64,
        sender: &mut impl Sender,
    ) {
        self.assess_registration(ctx, &Registration { chapter, revision }, true, sender)
            .await;
    }

    async fn assess_registration(
        &self,
        ctx: &WorkerContext<'_>,
        item: &Registration<'_>,
        resume: bool,
        sender: &mut impl Sender,
    ) {
        if !self.audit.reserve(item.revision) {
            return;
        }
        let status = if !self.settings.allow_provider || ctx.control.draining() {
            "deferred"
        } else {
            self.audit_one(ctx, item, resume, sender)
                .await
                .unwrap_or("local_error")
        };
        if matches!(status, "rejected" | "review_required") {
            self.enqueue_repair(item.chapter, item.revision);
        }
        self.audit.record(status);
    }

    pub(super) fn audit_location<'a>(&'a self, chapter: &'a str) -> AuditLocation<'a> {
        AuditLocation {
            project: &self.project,
            output_directory: &self.settings.output_directory,
            epub: &self.epub,
            chapter,
            suffix: &self.settings.suffix,
        }
    }

    async fn audit_one(
        &self,
        ctx: &WorkerContext<'_>,
        item: &Registration<'_>,
        resume: bool,
        sender: &mut impl Sender,
    ) -> Result<&'static str> {
        let location = self.audit_location(item.chapter);
        let Some(snapshot) = location.load(item.revision).map_err(|_| Error::Storage)? else {
            return Ok("stale_revision");
        };
        let status = snapshot.row()["quality_status"].as_str();
        if !matches!(status, Some("pending" | "deterministic_accepted"))
            && !(resume && status == Some("audit_unavailable"))
        {
            return Ok("already_assessed");
        }
        let source = snapshot.row()["source_content"]
            .as_str()
            .ok_or(Error::InvalidConfiguration)?;
        let authority = self
            .bindings()?
            .chapter_authority(item.chapter, source)
            .map_err(|_| Error::InvalidConfiguration)?;
        let input = AuditRequest {
            request: self.request(ctx),
            authority: &authority,
            enabled: true,
        };
        let report = semantic_audit::run(ctx.lease, snapshot.clone(), input, sender).await;
        let result = match report {
            Ok(Some(report)) => report.result().clone(),
            Err(Error::Budget { .. }) => semantic::unavailable(
                "RequestBudget",
                "Insufficient reserved quota for semantic audit",
            ),
            Err(Error::Cancelled | Error::Draining) | Ok(None) => return Ok("deferred"),
            Err(error) => return Err(error),
        };
        let status = location
            .persist(&snapshot, &result, wall_time()?)
            .map_err(|_| Error::Storage)?;
        Ok(persisted(status))
    }
}
