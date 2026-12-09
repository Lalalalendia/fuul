//! Explicit step-driven split worker. Each successful provider start is
//! followed by a queue CAS before any further provider call or local work.
use super::{scope::Owned,wire,Live,PrimaryChapter,Sender};
use crate::{session::KeyLease,types::{Error,Request,Result}};
use fuul_source_core::{chapter_pipeline,chapter_split};
use fuul_storage_core::queue::Queue;
use serde_json::{json,Value};

mod authority;
mod response;

pub struct SplitChapter<'a> {
    pub primary: PrimaryChapter<'a>,
    pub soft_target: usize,
    pub log_prefix: &'a str,
}

impl KeyLease<'_> {
    pub async fn process_split_chapter(&self, queue: &Queue, input: SplitChapter<'_>, observer: &mut (dyn FnMut(Value)+Send)) -> Result<Value> {
        run(self,queue,input,&mut Live(observer)).await
    }
}

pub(super) async fn run(lease: &KeyLease<'_>, queue: &Queue, input: SplitChapter<'_>, sender: &mut impl Sender) -> Result<Value> {
    if input.primary.request.cancel.is_cancelled() {
        return Err(Error::Cancelled);
    }
    let Some(owned) = Owned::load(queue,&input.primary.publication)? else {
        return Ok(json!({"status":"STALE_OWNER"}));
    };
    let (scope,checkpoint) = authority::load(&owned,&input)?;
    if !owned.saved() {
        return authority::stage(queue,&owned,&checkpoint,&[],input.primary.publication.now,"SPLIT_PENDING");
    }
    let Some(node) = chapter_split::next(scope.input(),&checkpoint).map_err(|_| Error::InvalidConfiguration)? else {
        return authority::publish(queue,&owned,&input,&scope,&checkpoint);
    };
    if node["kind"] != "pending_leaf" {
        let result = chapter_split::settle(scope.input(),&checkpoint,owned.view.debts(),owned.view.parent())
            .map_err(|_| Error::InvalidConfiguration)?;
        return authority::settle(queue,&owned,&result,input.primary.publication.now);
    }
    input.primary.request.allowed()?;
    send_leaf(lease,queue,&input,sender,&owned,&scope,&checkpoint,&node).await
}

async fn send_leaf(lease: &KeyLease<'_>, queue: &Queue, input: &SplitChapter<'_>, sender: &mut impl Sender,
    owned: &Owned, scope: &chapter_split::Scope, checkpoint: &Value, node: &Value) -> Result<Value> {
    let source = node["source_html"].as_str().ok_or(Error::InvalidConfiguration)?;
    let job = node["job_id"].as_str().ok_or(Error::InvalidConfiguration)?;
    let prepared = chapter_pipeline::prepare(source,&owned.chapter,job).map_err(|_| Error::InvalidConfiguration)?;
    authority::check_leaf(&prepared,node,scope)?;
    let settings = wire::settings(input.primary.request.settings,&prepared,job,input.primary.custom_prompt,input.primary.glossary_context)?;
    let execution = sender.send(lease,Request {settings:&settings,role:"translation",..input.primary.request}).await?;
    response::save(queue,owned,scope,checkpoint,&prepared,&execution,input.primary.publication.now)
}
