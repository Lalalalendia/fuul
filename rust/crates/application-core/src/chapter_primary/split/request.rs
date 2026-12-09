//! Build and send exactly one source-checked pending leaf.
use super::super::{wire, PrimaryChapter, Sender};
use crate::{
    session::KeyLease,
    types::{Error, Execution, Request, Result},
};
use fuul_source_core::chapter_pipeline;
use serde_json::Value;

fn check_leaf(prepared: &Value, node: &Value, cap: usize) -> Result<()> {
    let atoms = prepared["atoms"]
        .as_array()
        .ok_or(Error::InvalidConfiguration)?;
    let ids = node["source_unit_ids"]
        .as_array()
        .ok_or(Error::InvalidConfiguration)?;
    if atoms.is_empty()
        || atoms.len() != ids.len()
        || atoms.len() > cap
        || prepared["cleaned_source"] != node["source_html"]
    {
        return Err(Error::InvalidEnvelope);
    }
    Ok(())
}

pub(super) async fn send(
    lease: &KeyLease<'_>,
    input: &PrimaryChapter<'_>,
    sender: &mut impl Sender,
    chapter: &str,
    cap: usize,
    node: &Value,
) -> Result<(Value, Execution)> {
    let source = node["source_html"]
        .as_str()
        .ok_or(Error::InvalidConfiguration)?;
    let job = node["job_id"].as_str().ok_or(Error::InvalidConfiguration)?;
    let prepared =
        chapter_pipeline::prepare(source, chapter, job).map_err(|_| Error::InvalidConfiguration)?;
    check_leaf(&prepared, node, cap)?;
    let settings = wire::settings(
        input.request.settings,
        &prepared,
        job,
        input.custom_prompt,
        input.glossary_context,
    )?;
    let execution = sender
        .send(
            lease,
            Request {
                settings: &settings,
                role: "translation",
                ..input.request
            },
        )
        .await?;
    Ok((prepared, execution))
}
