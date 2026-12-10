//! Generate one scoped candidate; independent verification and promotion
//! use the existing durable candidate continuation in the next queue sweep.
use super::super::ProjectDriver;
use crate::{
    session_runtime::{snapshot::wall_time, worker::WorkerContext},
    targeted_repair::{self, Live, Sender},
    types::{Error, Result},
};

impl ProjectDriver {
    pub(super) async fn generate_repair(
        &self,
        ctx: &WorkerContext<'_>,
        chapter: &str,
        revision: i64,
    ) {
        let status = self
            .generate_repair_with(ctx, chapter, revision, &mut Live(&mut |_| {}))
            .await
            .unwrap_or("local_error");
        self.audit.repair_record(status);
    }

    pub(in super::super) async fn generate_repair_with(
        &self,
        ctx: &WorkerContext<'_>,
        chapter: &str,
        revision: i64,
        sender: &mut impl Sender,
    ) -> Result<&'static str> {
        if !self.settings.targeted_repair_enabled
            || !self.settings.allow_provider
            || ctx.control.draining()
        {
            return Ok("deferred");
        }
        let location = self.audit_location(chapter);
        let Some(draft) = location
            .prepare_repair(revision)
            .map_err(|_| Error::Storage)?
        else {
            return Ok("not_eligible");
        };
        let report =
            targeted_repair::generate(ctx.lease, draft, self.request(ctx), true, sender).await;
        let report = match report {
            Ok(Some(report)) => report,
            Err(Error::Budget { .. }) => return Ok("quota_deferred"),
            Err(Error::Cancelled | Error::Draining) | Ok(None) => return Ok("deferred"),
            Err(error) => return Err(error),
        };
        let result = report.persist_mapped(&location, &self.bindings()?, wall_time()?)?;
        Ok(match result["status"].as_str() {
            Some("REPAIR_PENDING_VERIFY") => "pending_verification",
            Some("ALREADY_PENDING") => "already_pending",
            Some("CANDIDATE_REJECTED") => "candidate_rejected",
            Some("STALE_DRAFT") => "stale_draft",
            Some("REPAIR_FAILED") => "generation_failed",
            _ => "local_error",
        })
    }
}
