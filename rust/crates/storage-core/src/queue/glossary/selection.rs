//! Prepare source-backed candidates using the original merge policy.
use super::{history, source::DiscoverySource};
use crate::Result;
use fuul_source_core::{glossary_batch::decode_reply, glossary_discovery as g};
use rusqlite::Connection;
use serde_json::{json, Value};

pub struct DiscoveryReply<'a> {
    pub raw: &'a str,
    pub partial: bool,
    pub network_partial: bool,
    pub initial: &'a [Value],
    pub non_terms: &'a [Value],
    pub mode: &'a str,
    pub canonization_batch_size: i64,
}

pub(super) fn mode(name: &str) -> Result<()> {
    history::mode(name)
}

pub(super) fn prepare(
    conn: &Connection,
    source: &DiscoverySource,
    reply: &DiscoveryReply<'_>,
) -> Result<(Vec<Value>, bool, Value)> {
    let (payload, partial) = decode_reply(reply.raw, reply.partial, reply.network_partial)?;
    let (valid, rejected) = g::validate_discovery(&payload, source.documents());
    let db = history::rows(conn, reply.mode, false)?;
    let context = if reply.initial.is_empty() {
        db
    } else {
        g::merge(reply.initial, &db, reply.mode)
    };
    let (mut existing, new, skipped) = g::partition(&valid, &context, reply.non_terms);
    if reply.mode == "supplement" {
        existing.clear();
    }
    let stats = json!({"existing":existing.len(),"new":new.len(),"total":existing.len()+new.len(),
        "partial":partial,"skipped_non_terms":skipped.len(),"rejected":rejected});
    existing.extend(new);
    Ok((existing, partial, stats))
}
