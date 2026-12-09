//! Explicit step-driven split worker. Each successful provider start is
//! followed by a queue CAS before any further provider call or local work.
use super::{scope::Owned, Live, PrimaryChapter, Sender};
use crate::{
    session::KeyLease,
    types::{Error, Result},
};
use fuul_source_core::chapter_split;
use fuul_storage_core::queue::Queue;
use serde_json::{json, Value};

mod authority;
mod request;

pub struct SplitChapter<'a> {
    pub primary: PrimaryChapter<'a>,
    pub soft_target: usize,
    pub log_prefix: &'a str,
}

impl KeyLease<'_> {
    pub async fn process_split_chapter(
        &self,
        queue: &Queue,
        input: SplitChapter<'_>,
        observer: &mut (dyn FnMut(Value) + Send),
    ) -> Result<Value> {
        run(self, queue, input, &mut Live(observer)).await
    }
}

pub(super) async fn run(
    lease: &KeyLease<'_>,
    queue: &Queue,
    input: SplitChapter<'_>,
    sender: &mut impl Sender,
) -> Result<Value> {
    if input.primary.request.cancel.is_cancelled() {
        return Err(Error::Cancelled);
    }
    let Some(owned) = Owned::load(queue, &input.primary.publication)? else {
        return Ok(json!({"status":"STALE_OWNER"}));
    };
    let (scope, checkpoint) =
        authority::load(&owned, &input.primary, input.soft_target, input.log_prefix)?;
    if !owned.saved() {
        return authority::stage(
            queue,
            &owned,
            &checkpoint,
            &[],
            input.primary.publication.now,
            "SPLIT_PENDING",
        );
    }
    let Some(node) =
        chapter_split::next(scope.input(), &checkpoint).map_err(|_| Error::InvalidConfiguration)?
    else {
        return authority::publish(queue, &owned, &input.primary, &scope, &checkpoint);
    };
    if node["kind"] != "pending_leaf" {
        let result = chapter_split::settle(
            scope.input(),
            &checkpoint,
            owned.view.debts(),
            owned.view.parent(),
        )
        .map_err(|_| Error::InvalidConfiguration)?;
        return authority::settle(queue, &owned, &result, input.primary.publication.now);
    }
    input.primary.request.allowed()?;
    let (prepared, execution) = request::send(
        lease,
        &input.primary,
        sender,
        &owned.chapter,
        scope.input().soft_target,
        &node,
    )
    .await?;
    authority::save(
        queue,
        &owned,
        &scope,
        &checkpoint,
        &prepared,
        &execution,
        input.primary.publication.now,
    )
}
