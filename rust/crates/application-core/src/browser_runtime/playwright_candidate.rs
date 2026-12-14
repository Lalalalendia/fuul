//! Experimental browser-worker client in the real application workspace.
//! Restricted to the local acceptance fixture until the site adapters and
//! legacy profile lifecycle have been reviewed. No production routing change.
mod process;
mod reader_pilot;
mod source;
mod wire;

pub use reader_pilot::read_public_chapter;
pub use source::{ChapterRead, SourceLayout};

use self::process::PipeProcess;
use super::profile::Profile;
use fuul_storage_core::project_store::{fixture_write::FixtureWriteSession, ProjectStore};
use serde_json::{json, Value};
use std::{path::Path, time::Duration};

type Result<T> = std::result::Result<T, String>;

pub struct CandidateWorker {
    process: PipeProcess,
    profile: Option<Profile>,
    origin: String,
    next_id: u64,
    poisoned: bool,
}

impl CandidateWorker {
    /// Explicit trusted executable, no search through PATH or shell invocation.
    /// Call on a dedicated synchronous worker, never on a GUI event loop.
    pub fn launch(binary: &Path, origin: &str) -> Result<Self> {
        wire::validate_origin(origin)?;
        let process = PipeProcess::launch(binary, origin, None)?;
        Self::from_process(process, origin)
    }

    fn from_process(process: PipeProcess, origin: &str) -> Result<Self> {
        // Startup can include first-use Chromium and endpoint security scans;
        // keep individual operation deadlines unchanged.
        let ready = process
            .read_for(Duration::from_secs(60))
            .map_err(|error| format!("browser worker startup: {error}"))?;
        if ready != json!({"protocol":1,"ready":true}) {
            return Err("browser worker handshake mismatch".into());
        }
        Ok(Self {
            process,
            profile: None,
            origin: origin.to_owned(),
            next_id: 1,
            poisoned: false,
        })
    }

    /// Fixture operations only. The child rejects every other operation.
    pub fn fixture_command(&mut self, request: Value) -> Result<Value> {
        if request["op"] == "close" {
            return Err("use confirmed browser worker close".into());
        }
        self.exchange(request)
    }

    fn exchange(&mut self, request: Value) -> Result<Value> {
        if self.poisoned {
            return Err("browser worker connection faulted".into());
        }
        let id = self.next_id;
        let bytes = wire::encode(request, id)?;
        self.next_id = id
            .checked_add(1)
            .ok_or("browser worker request ID overflow")?;
        // Never repeat a request that may already have reached the child.
        self.poisoned = true;
        self.process.write(bytes)?;
        let value = wire::receipt(self.process.read()?, id)?;
        self.poisoned = false;
        Ok(value)
    }

    pub fn close(mut self) -> Result<()> {
        if self.exchange(json!({"op":"close"}))? != json!({"closed":true}) {
            return Err("browser worker shutdown not confirmed".into());
        }
        self.process.finish()?;
        // Release only after the close receipt AND a successful child exit.
        self.profile.take();
        Ok(())
    }

    /// Reopen only an explicitly marked disposable test profile.
    /// The caller must not run this against a user's browser data.
    pub fn launch_fixture_profile(
        binary: &Path,
        origin: &str,
        path: &Path,
        account: i64,
    ) -> Result<Self> {
        wire::validate_origin(origin)?;
        let parent = path.parent().ok_or("missing fixture profile parent")?;
        if std::fs::read(parent.join(".fuul-browser-fixture"))
            .ok()
            .as_deref()
            != Some(b"disposable\n")
        {
            return Err("refusing non-fixture profile".into());
        }
        let marker = path.join(".my_project_profile.json");
        if !marker.is_file() {
            return Err("fixture profile must already be marked".into());
        }
        let mut profile = Profile::acquire_existing(path, account)?;
        let result = PipeProcess::launch(binary, origin, Some(path))
            .and_then(|process| Self::from_process(process, origin));
        match result {
            Ok(mut client) => {
                client.profile = Some(profile);
                Ok(client)
            }
            Err(error) => {
                // A failed startup cannot certify Chromium process-tree exit.
                profile.retain_lock();
                Err(error)
            }
        }
    }
}

impl Drop for CandidateWorker {
    fn drop(&mut self) {
        // An abandoned or uncertain session must not permit another owner.
        if let Some(profile) = &mut self.profile {
            profile.retain_lock();
        }
    }
}

impl CandidateWorker {
    /// Only the fixed synthetic chapter routes are available in protocol v1.
    /// No source URL, authenticated account, or existing database is accepted.
    pub fn read_fixture_chapter(
        &mut self,
        layout: SourceLayout,
        chapter: u32,
    ) -> Result<ChapterRead> {
        if !(1..=15).contains(&chapter) {
            return Err("invalid source fixture chapter".into());
        }
        let receipt = self.exchange(json!({
            "op":"source_chapter",
            "site":layout.name(),
            "chapter":chapter
        }))?;
        ChapterRead::decode(receipt, layout).inspect_err(|_| self.poisoned = true)
    }
}

/// Explicit, finite selection for the controlled local collection executor.
pub struct FixtureCollectionRequest<'a> {
    pub account: i64,
    pub project: i64,
    pub source: i64,
    pub layout: SourceLayout,
    pub chapters: &'a [u32],
}

fn fixture_indexes(chapters: &[u32]) -> Result<u32> {
    let indexes = chapters
        .iter()
        .copied()
        .collect::<std::collections::BTreeSet<_>>();
    if indexes.len() != chapters.len() || indexes.iter().any(|n| !(1..=9).contains(n)) {
        return Err("invalid or duplicate source fixture indexes".into());
    }
    indexes
        .last()
        .copied()
        .ok_or("empty source fixture selection".into())
}

fn source_identity(origin: &str, layout: SourceLayout) -> (String, String) {
    (
        format!("{origin}/source/{}", layout.name()),
        format!("{}.com", layout.name()),
    )
}

struct CapturedBatch {
    items: Vec<Value>,
    ready: Vec<i64>,
    unavailable: Vec<u32>,
}

impl CapturedBatch {
    fn receipt(self, inserted: Vec<i64>) -> Value {
        let preserved = self
            .ready
            .iter()
            .filter(|index| !inserted.contains(index))
            .copied()
            .collect::<Vec<_>>();
        json!({
            "ready":self.ready,"inserted":inserted,"preserved":preserved,
            "unavailable":self.unavailable
        })
    }
}

impl CandidateWorker {
    fn capture_fixture(
        &mut self,
        layout: SourceLayout,
        chapters: &[u32],
        url: &str,
        progress: &mut impl FnMut(&str, usize, usize) -> Result<bool>,
    ) -> Result<Option<CapturedBatch>> {
        fixture_indexes(chapters)?;
        if !progress("capture", 0, chapters.len())? {
            return Ok(None);
        }
        let mut batch = CapturedBatch {
            items: Vec::new(),
            ready: Vec::new(),
            unavailable: Vec::new(),
        };
        for (index, chapter) in chapters.iter().enumerate() {
            match self.read_fixture_chapter(layout, *chapter)? {
                ChapterRead::Ready(page) => {
                    batch.ready.push(i64::from(*chapter));
                    batch.items.push(json!({
                        "chapter_index":chapter,
                        "chapter_title":format!("Fixture chapter {chapter}"),
                        "chapter_url":format!("{url}/{chapter}"),
                        "source_text":page.text
                    }));
                }
                ChapterRead::Unavailable { .. } => batch.unavailable.push(*chapter),
            }
            if !progress("capture", index + 1, chapters.len())? {
                return Ok(None);
            }
        }
        Ok(Some(batch))
    }

    /// Retained low-level fixture adapter for the existing compatibility probe.
    /// New application callers use the exclusive guarded executor below.
    pub fn collect_fixture_source(
        &mut self,
        store: &mut ProjectStore,
        source: i64,
        layout: SourceLayout,
        chapters: &[u32],
    ) -> Result<Value> {
        let (url, domain) = source_identity(&self.origin, layout);
        let binding = store.get_source(source).map_err(|e| e.to_string())?;
        if binding["source_url"] != url
            || binding["domain"] != domain
            || !binding["catalog_kind"].is_null()
        {
            return Err("source fixture binding changed".into());
        }
        let batch = self
            .capture_fixture(layout, chapters, &url, &mut |_, _, _| Ok(true))?
            .ok_or("unexpected cancellation in uninterruptible fixture probe")?;
        let inserted = store
            .append_missing_source_chapters(source, &url, &domain, &batch.items)
            .map_err(|e| e.to_string())?;
        Ok(batch.receipt(inserted))
    }
}

/// Run on a dedicated synchronous executor with an admitted writable twin.
/// Neither real external pages nor authenticated browser profiles are allowed.
/// No append takes place if any protocol exchange or confirmed close fails.
pub fn collect_guarded_fixture_source(
    writer: &mut FixtureWriteSession,
    binary: &Path,
    origin: &str,
    request: FixtureCollectionRequest<'_>,
) -> Result<Value> {
    collect_guarded_fixture_source_controlled(writer, binary, origin, request, |_, _, _| Ok(true))
}

/// The owner acknowledges each bounded capture boundary and the final
/// commit boundary. Returning false cancels the entire append, but the
/// worker must still acknowledge close and exit successfully.
pub fn collect_guarded_fixture_source_controlled(
    writer: &mut FixtureWriteSession,
    binary: &Path,
    origin: &str,
    request: FixtureCollectionRequest<'_>,
    mut progress: impl FnMut(&str, usize, usize) -> Result<bool>,
) -> Result<Value> {
    wire::validate_origin(origin)?;
    let last = fixture_indexes(request.chapters)?;
    let scope = (request.account, request.project);
    let (url, domain) = source_identity(origin, request.layout);
    writer
        .collection_binding(scope, request.source, &url, &domain, i64::from(last))
        .map_err(|e| e.to_string())?;
    let mut client = CandidateWorker::launch(binary, origin)?;
    let batch = client.capture_fixture(request.layout, request.chapters, &url, &mut progress)?;
    client.close()?;
    let Some(batch) = batch else {
        return Ok(json!({"cancelled":true,"inserted":[]}));
    };
    let total = request.chapters.len();
    if !progress("commit", total, total)? {
        return Ok(json!({"cancelled":true,"inserted":[]}));
    }
    let inserted = writer
        .append_collected_source(scope, request.source, &url, &domain, &batch.items)
        .map_err(|e| e.to_string())?;
    Ok(batch.receipt(inserted))
}
