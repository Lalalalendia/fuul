//! Experimental browser-worker client in the real application workspace.
//! Restricted to the local acceptance fixture until the site adapters and
//! legacy profile lifecycle have been reviewed. No production routing change.
mod process;
mod source;
mod wire;

pub use source::{ChapterRead, SourceLayout};

use self::process::PipeProcess;
use serde_json::{json, Value};
use std::path::Path;

type Result<T> = std::result::Result<T, String>;

pub struct CandidateWorker {
    process: PipeProcess,
    next_id: u64,
    poisoned: bool,
}

impl CandidateWorker {
    /// Explicit trusted executable, no search through PATH or shell invocation.
    /// Call on a dedicated synchronous worker, never on a GUI event loop.
    pub fn launch(binary: &Path, origin: &str) -> Result<Self> {
        wire::validate_origin(origin)?;
        let process = PipeProcess::launch(binary, origin)?;
        if process.read()? != json!({"protocol":1,"ready":true}) {
            return Err("browser worker handshake mismatch".into());
        }
        Ok(Self {
            process,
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
        self.process.finish()
    }
}
