//! A single owned background checkpoint worker, matching the original
//! 750 ms coalescing interval. Explicit flush is a durability barrier.
use super::{identity::epub_signature, state::Queue};
use crate::Result;
use std::{
    path::{Path, PathBuf},
    sync::{mpsc, Arc},
    thread::{self, JoinHandle},
    time::Duration,
};

type Reply = std::result::Result<bool, String>;

enum Command {
    Flush(mpsc::Sender<Reply>),
    Stop(mpsc::Sender<Reply>),
}

struct Target {
    queue: Arc<Queue>,
    path: PathBuf,
    epub: PathBuf,
    signature: String,
    saved: Option<u64>,
}

impl Target {
    fn flush(&mut self) -> Result<bool> {
        if self.saved == Some(self.queue.revision()) {
            return Ok(false);
        }
        if epub_signature(&self.epub)? != self.signature {
            return Err("EPUB identity changed during queue session".into());
        }
        let epub = self.epub.to_str().ok_or("non-Unicode EPUB path")?;
        self.saved = Some(self.queue.save_revision(&self.path, epub, &self.signature)?);
        Ok(true)
    }

    fn reply(&mut self) -> Reply {
        self.flush().map_err(|error| error.to_string())
    }
}

pub struct Checkpoint {
    commands: mpsc::Sender<Command>,
    worker: Option<JoinHandle<()>>,
}

impl Checkpoint {
    /// Start only one checkpoint owner for a queue and recovery file.
    /// Restore an existing recovery queue before attaching the owner.
    pub fn start(queue: Arc<Queue>, path: &Path, epub: &Path) -> Result<Self> {
        let epub = epub.canonicalize()?;
        let path = if path.is_absolute() {
            path.to_owned()
        } else {
            std::env::current_dir()?.join(path)
        };
        if path == epub || path.canonicalize().ok().as_ref() == Some(&epub) {
            return Err("snapshot must not overwrite the source EPUB".into());
        }
        let signature = epub_signature(&epub)?;
        let target = Target {
            queue,
            path,
            epub,
            signature,
            saved: None,
        };
        let (commands, receiver) = mpsc::channel();
        let worker = thread::Builder::new()
            .name("queue-checkpoint".into())
            .spawn(move || run(target, receiver))?;
        Ok(Self {
            commands,
            worker: Some(worker),
        })
    }

    /// Wait for a coherent snapshot of all changes before this barrier.
    /// A failed snapshot leaves the revision dirty for another attempt.
    pub fn flush(&self) -> Result<bool> {
        self.request(Command::Flush)
    }

    /// Explicit shutdown reports the final save result. Drop is best effort.
    pub fn finish(mut self) -> Result<bool> {
        self.stop()
    }

    fn request(&self, command: impl FnOnce(mpsc::Sender<Reply>) -> Command) -> Result<bool> {
        let (tx, rx) = mpsc::channel();
        self.commands
            .send(command(tx))
            .map_err(|_| "checkpoint worker stopped")?;
        rx.recv()
            .map_err(|_| "checkpoint reply lost")?
            .map_err(Into::into)
    }

    fn stop(&mut self) -> Result<bool> {
        let Some(worker) = self.worker.take() else {
            return Ok(false);
        };
        let result = self.request(Command::Stop);
        worker.join().map_err(|_| "checkpoint worker panicked")?;
        result
    }
}

impl Drop for Checkpoint {
    fn drop(&mut self) {
        let _ = self.stop();
    }
}

fn run(mut target: Target, commands: mpsc::Receiver<Command>) {
    loop {
        match commands.recv_timeout(Duration::from_millis(750)) {
            Ok(Command::Flush(reply)) => {
                let _ = reply.send(target.reply());
            }
            Ok(Command::Stop(reply)) => {
                let _ = reply.send(target.reply());
                break;
            }
            Err(mpsc::RecvTimeoutError::Timeout) => {
                // Leave dirty on error, so the next interval or explicit
                // durability barrier retries. No raw payloads are logged.
                let _ = target.flush();
            }
            Err(mpsc::RecvTimeoutError::Disconnected) => break,
        }
    }
}

#[cfg(test)]
mod tests;
