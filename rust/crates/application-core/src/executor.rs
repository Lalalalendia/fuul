//! Orchestration only: validate, admit, commit, send and report the outcome.
use crate::{
    admission::{NetworkGrant, SchedulerGrant},
    policy,
    quota::Quota,
    session::KeyLease,
    types::{Error, Execution, Request, Result},
};
use fuul_provider_core::transport::{Attempt, PreparedRequest, TransportResult};
use serde_json::Value;
use std::future::Future;

struct Admitted {
    prepared: PreparedRequest,
    scheduler: SchedulerGrant,
    network: NetworkGrant,
    quota: Quota,
}

impl KeyLease<'_> {
    pub async fn execute(
        &self,
        input: Request<'_>,
        observer: &mut (dyn FnMut(Value) + Send),
    ) -> Result<Execution> {
        self.execute_with(input, |prepared| {
            self.session
                .client
                .send_prepared(prepared, input.cancel, observer)
        })
        .await
    }

    pub(crate) async fn execute_with<F, Fut>(
        &self,
        input: Request<'_>,
        send: F,
    ) -> Result<Execution>
    where
        F: FnOnce(PreparedRequest) -> Fut,
        Fut: Future<Output = TransportResult<Attempt>>,
    {
        input.allowed()?;
        let model_id = self
            .session
            .models
            .select(&self.session.provider, input.model_id)?;
        let input = Request {
            model_id: &model_id,
            ..input
        };
        let Admitted {
            prepared,
            scheduler,
            network,
            quota,
        } = self.admit(input).await?;
        let (mut scheduler, mut network, before, after) =
            commit_start(scheduler, network, quota, input).await?;
        let attempt = send(prepared).await.map_err(|_| Error::Transport)?;
        let (outcome, delay) = policy::health(&attempt.outcome);
        network.finish(outcome, delay)?;
        scheduler.backoff(&attempt.outcome)?;
        if attempt.outcome["status"] == "ok" {
            self.session.models.success(&model_id)?;
        }
        let key_status_saved = self.save_verified(&attempt).await;
        Ok(Execution {
            model_id,
            attempt,
            key_status_saved,
            remaining_before: before,
            remaining_after: after,
        })
    }

    async fn admit(&self, input: Request<'_>) -> Result<Admitted> {
        input.allowed()?;
        let session = self.session;
        if !session
            .pool
            .check(&self.key)
            .map_err(|_| Error::Admission)?
        {
            return Err(Error::Admission);
        }
        let model = session.model(input.model_id)?;
        self.check_saved_quota(input.model_id)?;
        let mut settings = policy::role_settings(input.settings, input.role);
        // Repair packs use the full output allowance of the actual selected
        // model, including a fallback selected after planning.
        if settings["_fuul_model_output_limit"] == true {
            let limit = policy::integer(&model["max_output_tokens"]);
            settings["max_output_tokens"] =
                serde_json::json!(if limit == 0 { 8192 } else { limit.max(1) });
        }
        let token_cost = policy::envelope(model, &session.provider, &settings)?;
        let prepared = session
            .client
            .prepare(model, &settings, &self.key)
            .map_err(|_| Error::InvalidConfiguration)?;
        let quota = Quota::new(
            session.ledger.clone(),
            &session.provider,
            &self.key,
            model,
            input.role,
        );
        quota.preflight().await?;
        let bucket = session
            .schedulers
            .get(
                "gemini",
                &self.key,
                input.model_id,
                policy::limits(model, &session.provider),
            )
            .map_err(|_| Error::Admission)?;
        let scheduler = SchedulerGrant::acquire(bucket, session.clock, input, token_cost).await?;
        quota.preflight().await?;
        let network = NetworkGrant::acquire(session.network.clone(), session.clock, input).await?;
        input.allowed()?;
        Ok(Admitted {
            prepared,
            scheduler,
            network,
            quota,
        })
    }
}

type Started = (SchedulerGrant, NetworkGrant, Option<i64>, Option<i64>);

async fn commit_start(
    mut scheduler: SchedulerGrant,
    network: NetworkGrant,
    quota: Quota,
    input: Request<'_>,
) -> Result<Started> {
    input.allowed()?;
    // Own both guards in the blocking task. If the async caller is dropped,
    // SQLite cannot finish a charge after the scheduler was already refunded.
    let cancel = input.cancel.clone();
    let drain = input.drain.clone();
    tokio::task::spawn_blocking(move || {
        if cancel.is_cancelled() {
            return Err(Error::Cancelled);
        }
        if drain.is_cancelled() {
            return Err(Error::Draining);
        }
        let (before, after) = quota.consume()?;
        scheduler.started();
        Ok((scheduler, network, before, after))
    })
    .await
    .map_err(|_| Error::Storage)?
}
