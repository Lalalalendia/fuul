//! Immutable per-step snapshots. A start without a settled receipt is HOLD.
//! Resume only the verified completed prefix; never automatically resend.
use super::capture::Prepared;
use fuul_source_core::{epub_export, epub_import};
use fuul_storage_core::{queue::Queue, Result};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    fs::{self, OpenOptions},
    io::{ErrorKind, Write},
    path::{Path, PathBuf},
};

const LIMIT: usize = 64;
const SNAPSHOT_MAX: u64 = 64 * 1024 * 1024;

fn path(root: &Path, plan: &Prepared) -> PathBuf {
    root.join(format!(".fuul-glossary-{}", plan.id))
}

fn exists(path: &Path) -> Result<bool> {
    match fs::symlink_metadata(path) {
        Ok(_) => Ok(true),
        Err(error) if error.kind() == ErrorKind::NotFound => Ok(false),
        Err(error) => Err(error.into()),
    }
}

fn bytes(path: &Path, max: u64) -> Result<Vec<u8>> {
    let meta = fs::symlink_metadata(path)?;
    if !meta.is_file() || meta.len() > max || path.canonicalize()? != path {
        return Err("invalid retained glossary file".into());
    }
    let bytes = fs::read(path)?;
    if bytes.len() as u64 > max {
        return Err("retained glossary file exceeds budget".into());
    }
    Ok(bytes)
}

fn digest(path: &Path, max: u64) -> Result<String> {
    Ok(format!("{:x}", Sha256::digest(bytes(path, max)?)))
}

fn read(path: &Path) -> Result<Value> {
    Ok(serde_json::from_slice(&bytes(path, 256 * 1024)?)?)
}

fn sync_directory(path: &Path) -> Result<()> {
    #[cfg(unix)]
    fs::File::open(path)?.sync_all()?;
    #[cfg(not(unix))]
    let _ = path;
    Ok(())
}

fn write(path: &Path, value: &Value) -> Result<()> {
    let mut file = OpenOptions::new().write(true).create_new(true).open(path)?;
    file.write_all(&serde_json::to_vec(value)?)?;
    file.sync_all()?;
    sync_directory(path.parent().ok_or("missing glossary directory")?)
}

pub(super) fn inspect(root: &Path, plan: &Prepared) -> Result<Value> {
    let folder = path(root, plan);
    if !exists(&folder)? {
        return Ok(json!({"status":"NEW","settled":0}));
    }
    if exists(&folder.join("inflight.json"))? {
        return Ok(json!({"status":"HOLD","settled":null}));
    }
    let job = Job::restore(folder, plan)?;
    let ready = job
        .queue
        .export_project_glossary(&plan.id, "supplement")
        .is_ok();
    Ok(json!({"status":if ready {"READY"} else {"RESUME"},"settled":job.settled}))
}

pub(super) struct Job {
    folder: PathBuf,
    epub: PathBuf,
    pub(super) queue: Queue,
    pub(super) settled: usize,
}

impl Job {
    fn snapshot_path(&self, index: usize) -> PathBuf {
        self.folder.join(format!("queue-{index}.sqlite"))
    }

    fn save(&self, index: usize) -> Result<()> {
        let snapshot = self.snapshot_path(index);
        if exists(&snapshot)? {
            return Err("glossary checkpoint already exists".into());
        }
        self.queue.save_for_epub(&snapshot, &self.epub)?;
        let reply_sha256 = if index > 0 {
            Some(digest(
                &self.folder.join(format!("reply-{index}.sqlite")),
                SNAPSHOT_MAX,
            )?)
        } else {
            None
        };
        let receipt = json!({
            "settled":index,"sha256":digest(&snapshot,SNAPSHOT_MAX)?,
            "reply_sha256":reply_sha256
        });
        write(&self.folder.join(format!("step-{index}.json")), &receipt)
    }

    fn fresh(folder: PathBuf, plan: &Prepared) -> Result<Self> {
        fs::create_dir(&folder)?;
        sync_directory(folder.parent().ok_or("missing profile root")?)?;
        let epub = folder.join("source.epub");
        epub_export::create(&epub, &plan.book)?;
        let queue = Queue::new()?;
        queue.add(
            "discovery",
            &json!(["glossary_batch_task",epub,plan.paths,{"phase":"discovery"}]),
            0,
            0.0,
        )?;
        queue.bind_glossary_project(&plan.id, &plan.initial)?;
        let job = Self {
            folder,
            epub,
            queue,
            settled: 0,
        };
        job.verify_epub(plan)?;
        write(
            &job.folder.join("identity.json"),
            &json!({
                "identity":plan.identity,"epub_sha256":digest(&job.epub,4*1024*1024)?
            }),
        )?;
        job.save(0)?;
        Ok(job)
    }

    fn verify_epub(&self, plan: &Prepared) -> Result<()> {
        for (path, chapter) in plan.paths.iter().zip(&plan.book.chapters) {
            if epub_import::read_original_chapter(&self.epub, path)? != chapter.content {
                return Err("retained glossary EPUB differs from reviewed source".into());
            }
        }
        Ok(())
    }

    fn restore(folder: PathBuf, plan: &Prepared) -> Result<Self> {
        if !fs::symlink_metadata(&folder)?.is_dir() || folder.canonicalize()? != folder {
            return Err("redirected retained glossary job".into());
        }
        if exists(&folder.join("inflight.json"))? {
            return Err("HOLD: previous glossary send outcome unresolved".into());
        }
        let epub = folder.join("source.epub");
        let identity = read(&folder.join("identity.json"))?;
        if identity["identity"] != plan.identity
            || identity["epub_sha256"] != digest(&epub, 4 * 1024 * 1024)?
        {
            return Err("retained glossary identity changed".into());
        }
        let settled = prefix(&folder)?;
        let snapshot = folder.join(format!("queue-{settled}.sqlite"));
        let queue = Queue::restore_for_epub(&snapshot, &epub, 0.0)?;
        queue.check_glossary_project(&plan.id)?;
        let job = Self {
            folder,
            epub,
            queue,
            settled,
        };
        job.verify_epub(plan)?;
        Ok(job)
    }

    pub(super) fn open(root: &Path, plan: &Prepared) -> Result<Self> {
        let folder = path(root, plan);
        if exists(&folder)? {
            Self::restore(folder, plan)
        } else {
            Self::fresh(folder, plan)
        }
    }

    pub(super) fn begin(&self, task: &str, plan: &Prepared) -> Result<()> {
        if self.settled >= LIMIT {
            return Err("glossary job request lifetime limit reached".into());
        }
        write(
            &self.folder.join("inflight.json"),
            &json!({"step":self.settled+1,"task":task,"approval":plan.review()}),
        )
    }

    pub(super) fn retain(&self) -> Result<()> {
        let file = self
            .folder
            .join(format!("reply-{}.sqlite", self.settled + 1));
        if exists(&file)? {
            return Err("glossary paid reply checkpoint already exists".into());
        }
        self.queue.save_for_epub(&file, &self.epub)
    }

    pub(super) fn settle(&mut self) -> Result<()> {
        self.save(self.settled + 1)?;
        fs::remove_file(self.folder.join("inflight.json"))?;
        sync_directory(&self.folder)?;
        self.settled += 1;
        Ok(())
    }
}

fn prefix(folder: &Path) -> Result<usize> {
    let mut settled = None;
    for index in 0..=LIMIT {
        let step = folder.join(format!("step-{index}.json"));
        let snapshot = folder.join(format!("queue-{index}.sqlite"));
        let reply = folder.join(format!("reply-{index}.sqlite"));
        if !exists(&step)? {
            if exists(&snapshot)? || exists(&reply)? {
                return Err("incomplete retained glossary checkpoint".into());
            }
            continue;
        }
        if index != settled.map_or(0, |n| n + 1) {
            return Err("non-contiguous retained glossary prefix".into());
        }
        let value = read(&step)?;
        if value["settled"] != index || value["sha256"] != digest(&snapshot, SNAPSHOT_MAX)? {
            return Err("retained glossary checkpoint digest mismatch".into());
        }
        if index > 0 && value["reply_sha256"] != digest(&reply, SNAPSHOT_MAX)? {
            return Err("retained glossary reply digest mismatch".into());
        }
        settled = Some(index);
    }
    settled.ok_or_else(|| "missing initial glossary checkpoint".into())
}
