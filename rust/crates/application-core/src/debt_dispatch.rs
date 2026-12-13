//! One claimed debt batch through the real request admission and transport.
//! The manager decides when to call this boundary; no hidden retry loop.
use crate::{
    key_admission::wall_time,
    session::KeyLease,
    types::{Error, Execution, Request, Result},
};
use fuul_source_core::request_budget;
use fuul_storage_core::queue::Queue;
use serde_json::{json, Map, Value};
use std::collections::VecDeque;

mod claimed;
mod outcome;
mod shape;
pub(crate) use shape::settings as repair_settings;

use claimed::Claimed;

pub struct DebtDispatch<'a> {
    /// Unique worker generation, never a reused display name.
    pub worker: &'a str,
    pub request: Request<'a>,
    /// Build glossary and style for each actual subpack, including split packs.
    /// No provider calls should be made by this context callback.
    pub context: &'a (dyn Fn(&Value) -> (String, String) + Send + Sync),
}

pub(crate) struct ScopedDebtDispatch<'a> {
    pub worker: &'a str,
    pub request: Request<'a>,
    pub context: &'a (dyn Fn(&Value) -> Result<(String, String)> + Send + Sync),
}

#[derive(Default)]
pub struct DebtReport {
    pub claimed: usize,
    /// Attempts returned by the executor, not a substitute for the RPD ledger.
    pub observed_attempts: usize,
    pub splits: usize,
    pub commits: Vec<Value>,
    pub released: usize,
    /// Sanitized stop condition for the owning worker manager.
    pub stop: Option<Value>,
}

trait Sender {
    async fn send(&mut self, lease: &KeyLease<'_>, request: Request<'_>) -> Result<Execution>;
}

struct Live<'a>(&'a mut (dyn FnMut(Value) + Send));

impl Sender for Live<'_> {
    async fn send(&mut self, lease: &KeyLease<'_>, request: Request<'_>) -> Result<Execution> {
        lease.execute(request, self.0).await
    }
}

impl KeyLease<'_> {
    pub async fn process_debts(
        &self,
        queue: &Queue,
        input: DebtDispatch<'_>,
        observer: &mut (dyn FnMut(Value) + Send),
    ) -> Result<DebtReport> {
        dispatch(self, queue, input, &mut Live(observer)).await
    }

    pub(crate) async fn process_debts_scoped(
        &self,
        queue: &Queue,
        input: ScopedDebtDispatch<'_>,
        observer: &mut (dyn FnMut(Value) + Send),
    ) -> Result<DebtReport> {
        dispatch_scoped(self, queue, input, &mut Live(observer)).await
    }
}

async fn dispatch(
    lease: &KeyLease<'_>,
    queue: &Queue,
    input: DebtDispatch<'_>,
    sender: &mut impl Sender,
) -> Result<DebtReport> {
    let context = |pack: &Value| Ok((input.context)(pack));
    dispatch_scoped(
        lease,
        queue,
        ScopedDebtDispatch {
            worker: input.worker,
            request: input.request,
            context: &context,
        },
        sender,
    )
    .await
}

fn validate_dispatch(input: &ScopedDebtDispatch<'_>) -> Result<()> {
    input.request.allowed()?;
    if !input.request.settings.is_object() || input.worker.is_empty() {
        return Err(Error::InvalidConfiguration);
    }
    Ok(())
}

async fn dispatch_scoped(
    lease: &KeyLease<'_>,
    queue: &Queue,
    input: ScopedDebtDispatch<'_>,
    sender: &mut impl Sender,
) -> Result<DebtReport> {
    validate_dispatch(&input)?;
    let session = lease.session;
    let active = session
        .models
        .select(&session.provider, input.request.model_id)?;
    let base = shape::budget(session.model(&active)?);
    let now = wall_time()?;
    let rows = queue
        .claim_debts(
            input.worker,
            24,
            base["max_source_chars"].as_i64().unwrap_or(12000),
            now,
        )
        .map_err(|_| Error::Storage)?;
    let mut guard = Claimed::new(queue, input.worker, &rows, now);
    let mut report = DebtReport {
        claimed: rows.len(),
        ..DebtReport::default()
    };
    let mut packs = prepare(&rows, &base, &mut guard, &mut report, now)?;
    while let Some(pack) = packs.pop_front() {
        let ids = shape::ids(&pack);
        let role = format!("{}_repair", pack["kind"].as_str().unwrap_or(""));
        let (glossary, style) = (input.context)(&pack)?;
        let settings = shape::settings(input.request.settings, &pack, &glossary, &style)?;
        let request = Request {
            role: &role,
            settings: &settings,
            ..input.request
        };
        match sender.send(lease, request).await {
            Ok(execution) => {
                report.observed_attempts += 1;
                if outcome::apply(
                    &execution,
                    &pack,
                    &ids,
                    &mut guard,
                    &mut report.commits,
                    &mut report.released,
                    &mut report.stop,
                )? {
                    break;
                }
            }
            Err(Error::InvalidEnvelope) if ids.len() > 1 => {
                let mut split = request_budget::split_pack(&pack, "L", "R");
                let right = split.pop().ok_or(Error::InvalidConfiguration)?;
                let left = split.pop().ok_or(Error::InvalidConfiguration)?;
                packs.push_front(right);
                packs.push_front(left);
                report.splits += 1;
            }
            Err(error) => {
                outcome::admission(
                    lease,
                    error,
                    &ids,
                    &mut guard,
                    &mut report.released,
                    &mut report.stop,
                )?;
                break;
            }
        }
    }
    report.released += guard.release_all("NOT ATTEMPTED after earlier debt subpack stopped")?;
    Ok(report)
}

fn prepare(
    rows: &[Value],
    base: &Value,
    guard: &mut Claimed<'_>,
    report: &mut DebtReport,
    now: f64,
) -> Result<VecDeque<Value>> {
    let mut items = Vec::new();
    let mut errors = Map::new();
    for row in rows {
        match request_budget::debt_item(row, now) {
            Ok(item) => items.push(item),
            Err(_) => {
                if let Some(id) = row["debt_id"].as_str() {
                    errors.insert(
                        id.to_owned(),
                        json!("INTERNAL_SCOPE_MISMATCH: durable debt scope hash corrupted"),
                    );
                }
            }
        }
    }
    if !errors.is_empty() {
        report.commits.push(guard.commit(&Map::new(), &errors)?);
    }
    let budget = shape::after_truncation(base, rows);
    let packs = request_budget::pack_items(&items, &budget, "debt")
        .map_err(|_| Error::InvalidConfiguration)?;
    Ok(packs.into())
}

#[cfg(test)]
mod tests;
