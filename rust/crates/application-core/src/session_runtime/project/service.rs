//! Restart from existing project quality states, not by retranslating chapters.
//! Work is attempted at most once per session, on an admitted key lease.
use super::{
    audit_stats::{AuditStats, Kind, Work},
    config::ProjectSettings,
    ProjectDriver,
};
use crate::{
    semantic_audit::Live,
    session_runtime::{
        snapshot::RuntimeConfig,
        worker::{WorkerContext, WorkerExit},
    },
    types::{Error, Result},
};
use fuul_storage_core::quality_store::QualityStore;

mod repair;

impl ProjectDriver {
    pub(super) fn load_quality_work(
        config: &RuntimeConfig,
        settings: &ProjectSettings,
    ) -> Result<AuditStats> {
        let state = AuditStats::default();
        if !settings.allow_provider
            || !(settings.semantic_audit_enabled && settings.continue_audits
                || settings.targeted_repair_enabled)
        {
            return Ok(state);
        }
        let store = QualityStore::open(&config.project).map_err(|_| Error::Storage)?;
        for row in store
            .quality_continuation(&settings.suffix, &settings.provider)
            .map_err(|_| Error::Storage)?
        {
            let kind = match row["quality_status"].as_str() {
                Some("pending" | "deterministic_accepted" | "audit_unavailable")
                    if settings.semantic_audit_enabled && settings.continue_audits =>
                {
                    Kind::Audit
                }
                Some("rejected" | "review_required") if settings.targeted_repair_enabled => {
                    Kind::Repair
                }
                _ => continue,
            };
            let chapter = row["original_path"]
                .as_str()
                .ok_or(Error::Storage)?
                .to_owned();
            let revision = row["revision_id"].as_i64().ok_or(Error::Storage)?;
            state.enqueue(Work {
                kind,
                chapter,
                revision,
            });
        }
        Ok(state)
    }

    pub(super) fn enqueue_repair(&self, chapter: &str, revision: i64) {
        if self.settings.targeted_repair_enabled && self.settings.allow_provider {
            self.audit.enqueue(Work {
                kind: Kind::Repair,
                chapter: chapter.to_owned(),
                revision,
            });
        }
    }

    pub(super) async fn quality_service_step(
        &self,
        ctx: &WorkerContext<'_>,
    ) -> Result<Option<WorkerExit>> {
        if ctx.control.draining() || !self.settings.allow_provider {
            return Ok(Some(WorkerExit::Idle));
        }
        let Some(work) = self.audit.next() else {
            return Ok(Some(WorkerExit::Idle));
        };
        match work.kind {
            Kind::Audit => {
                self.continue_audit(ctx, &work.chapter, work.revision, &mut Live(&mut |_| {}))
                    .await
            }
            Kind::Repair => {
                self.generate_repair(ctx, &work.chapter, work.revision)
                    .await
            }
        }
        Ok(None)
    }
}
