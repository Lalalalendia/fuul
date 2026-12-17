//! Ordinary workspaces can export a reviewed package, never recorded receipts.
use super::cli::{now, Args, Request};
use fuul_source_core::chapter_context::sha;
use fuul_storage_core::{
    project_store::publication_handoff::{prepare_handoff, Handoff},
    workspace_profile, Result,
};
use serde_json::{json, Value};
use std::{
    collections::HashSet,
    fs::{self, OpenOptions},
    io::{Cursor, Write},
    path::{Path, PathBuf},
    time::{SystemTime, UNIX_EPOCH},
};
use zip::{write::SimpleFileOptions, CompressionMethod, ZipWriter};

fn marker(root: &Path, name: &str, expected: &[u8]) -> Result<()> {
    let path = root.join(name);
    let meta = fs::symlink_metadata(&path)?;
    if !meta.is_file()
        || path.canonicalize()? != path
        || meta.len() != expected.len() as u64
        || fs::read(&path)? != expected
    {
        return Err("ordinary local publication workspace required".into());
    }
    Ok(())
}

fn destination(root: &Path, requested: &Path) -> Result<PathBuf> {
    if !requested.is_absolute() || requested.extension().and_then(|s| s.to_str()) != Some("zip") {
        return Err("choose a new absolute .zip destination".into());
    }
    let parent = requested
        .parent()
        .ok_or("missing publication destination")?
        .canonicalize()?;
    if !parent.is_dir() || parent.starts_with(root) {
        return Err("export outside the working copy".into());
    }
    let filename = requested.file_name().ok_or("missing archive name")?;
    Ok(parent.join(filename))
}

fn archive(handoff: Handoff) -> Result<(Vec<u8>, Value)> {
    let mut zip = ZipWriter::new(Cursor::new(Vec::new()));
    let options = SimpleFileOptions::default().compression_method(CompressionMethod::Deflated);
    let mut files = Vec::new();
    let mut seen = HashSet::new();
    for (name, body) in handoff.documents {
        if !seen.insert(name.clone()) || body.is_empty() {
            return Err("duplicate or empty publication document".into());
        }
        zip.start_file(&name, options)?;
        zip.write_all(body.as_bytes())?;
        files.push(json!({"name":name,"bytes":body.len(),"sha256":sha(&body)}));
    }
    if files.is_empty() {
        return Err("empty publication package".into());
    }
    let manifest = json!({
        "schema":1,"purpose":"MANUAL_PUBLICATION_ONLY","remote_requests":0,
        "review":handoff.review,"documents":files
    });
    zip.start_file("manifest.json", options)?;
    zip.write_all(&serde_json::to_vec_pretty(&manifest)?)?;
    zip.start_file("README.txt", options)?;
    zip.write_all(b"Manual publication only. No site request or publication receipt.\n\
        Review manifest.json and copy the matching HTML/TXT body into the site editor.\n\
        Check actual account, subscription level, schedule and remote chapter ID before publishing.\n\
        Export does not reserve a chapter or mark it published. Do not upload twice.\n")?;
    let bytes = zip.finish()?.into_inner();
    if bytes.len() > 40 * 1024 * 1024 {
        return Err("publication archive exceeds export budget".into());
    }
    Ok((bytes, manifest))
}

pub(super) fn run(args: &Args, request: Request) -> Result<Value> {
    if !workspace_profile::is_live(&args.root)? {
        marker(&args.root, ".fuul-test-profile", b"disposable\n")?;
        marker(
            &args.root,
            ".fuul-workspace-ready",
            b"FUUL local workspace v1\n",
        )?;
    }
    if request.consent.as_deref() != Some("EXPORT_FOR_MANUAL_PUBLICATION_ONLY") {
        return Err("explicit export consent required".into());
    }
    let expected = request
        .expected
        .as_deref()
        .ok_or("missing review fingerprint")?;
    now(&request)?;
    let target = destination(
        &args.root,
        request
            .destination
            .as_deref()
            .ok_or("missing export path")?,
    )?;
    let db = args.root.join("projects.sqlite3");
    if !fs::symlink_metadata(&db)?.is_file() || db.canonicalize()? != db {
        return Err("invalid publication database".into());
    }
    let handoff = prepare_handoff(
        &db,
        args.owner,
        args.project,
        &request.selection,
        &request.now,
        expected,
    )?;
    let (bytes, manifest) = archive(handoff)?;
    publish_file(&target, &bytes)?;
    Ok(json!({
        "status":"MANUAL_PUBLICATION_EXPORTED","fingerprint":expected,
        "documents":manifest["documents"].as_array().map_or(0, Vec::len),
        "bytes":bytes.len(),"remote_requests":0,"production_authority":false
    }))
}

// Link only a fully flushed stage; never overwrite a file even if another
// process creates it between our review and final publication of the archive.
fn publish_file(target: &Path, bytes: &[u8]) -> Result<()> {
    let parent = target.parent().ok_or("missing archive parent")?;
    let nonce = SystemTime::now().duration_since(UNIX_EPOCH)?.as_nanos();
    let stage = parent.join(format!(
        ".fuul-export-{}-{nonce}.partial",
        std::process::id()
    ));
    let mut file = OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(&stage)?;
    let result = file.write_all(bytes).and_then(|_| file.sync_all());
    drop(file);
    let result = result.and_then(|_| fs::hard_link(&stage, target));
    let _ = fs::remove_file(&stage);
    result?;
    Ok(())
}
