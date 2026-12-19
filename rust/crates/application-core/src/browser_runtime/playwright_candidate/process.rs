//! Own only the explicitly launched browser-worker process and its pipes.
use super::wire;
use serde_json::Value;
use std::{
    io::{BufReader, Write},
    path::Path,
    process::{Child, Command, ExitStatus, Stdio},
    sync::mpsc::{self, Receiver, SyncSender},
    thread,
    time::{Duration, Instant},
};

type Result<T> = std::result::Result<T, String>;

pub(super) struct PipeProcess {
    child: Child,
    input: Option<SyncSender<Vec<u8>>>,
    output: Receiver<Result<Value>>,
}

impl PipeProcess {
    pub(super) fn launch(binary: &Path, origin: &str, profile: Option<&Path>) -> Result<Self> {
        let mut command = Self::command(binary)?;
        if let Some(path) = profile {
            command.args(["worker-profile", origin]).arg(path);
        } else {
            command.args(["worker", origin]);
        }
        Self::spawn(command)
    }

    pub(super) fn launch_reader(
        binary: &Path,
        url: &str,
        fixture_origin: Option<&str>,
    ) -> Result<Self> {
        let mut command = Self::command(binary)?;
        if let Some(origin) = fixture_origin {
            command.args(["reader-pilot-fixture", url, origin]);
        } else {
            command.args(["reader-pilot", url, "--allow-public-read"]);
        }
        Self::spawn(command)
    }

    fn command(binary: &Path) -> Result<Command> {
        let binary = binary
            .canonicalize()
            .map_err(|_| "browser worker executable unavailable")?;
        if !binary.is_file() {
            return Err("invalid browser worker executable".into());
        }
        Ok(Command::new(binary))
    }

    fn spawn(mut command: Command) -> Result<Self> {
        let mut child = command
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .map_err(|_| "cannot launch browser worker")?;
        let (Some(mut stdin), Some(stdout)) = (child.stdin.take(), child.stdout.take()) else {
            let _ = child.kill();
            let _ = child.wait();
            return Err("browser worker pipes unavailable".into());
        };
        let (input, writes) = mpsc::sync_channel::<Vec<u8>>(1);
        let (replies, output) = mpsc::sync_channel(1);
        thread::spawn(move || {
            for bytes in writes {
                if stdin.write_all(&bytes).and_then(|_| stdin.flush()).is_err() {
                    break;
                }
            }
        });
        thread::spawn(move || {
            let mut reader = BufReader::new(stdout);
            loop {
                let value = wire::read(&mut reader);
                let failed = value.is_err();
                if replies.send(value).is_err() || failed {
                    break;
                }
            }
        });
        Ok(Self {
            child,
            input: Some(input),
            output,
        })
    }

    pub(super) fn write(&self, bytes: Vec<u8>) -> Result<()> {
        self.input
            .as_ref()
            .ok_or("browser worker input closed")?
            .try_send(bytes)
            .map_err(|_| "browser worker write queue unavailable".into())
    }

    pub(super) fn read(&self) -> Result<Value> {
        self.read_for(Duration::from_secs(30))
    }

    pub(super) fn read_for(&self, limit: Duration) -> Result<Value> {
        self.output
            .recv_timeout(limit)
            .map_err(|error| match error {
                mpsc::RecvTimeoutError::Timeout => "browser worker reply timed out",
                mpsc::RecvTimeoutError::Disconnected => "browser worker output disconnected",
            })?
    }

    fn wait_for_exit(&mut self, limit: Duration) -> Result<Option<ExitStatus>> {
        let start = Instant::now();
        loop {
            if let Some(status) = self
                .child
                .try_wait()
                .map_err(|_| "cannot inspect browser worker")?
            {
                return Ok(Some(status));
            }
            if start.elapsed() >= limit {
                return Ok(None);
            }
            thread::sleep(Duration::from_millis(50));
        }
    }

    pub(super) fn finish(&mut self) -> Result<()> {
        self.input.take();
        match self.wait_for_exit(Duration::from_secs(10))? {
            Some(status) if status.success() => Ok(()),
            _ => Err("browser worker exit not confirmed".into()),
        }
    }
}

impl Drop for PipeProcess {
    fn drop(&mut self) {
        // EOF asks the worker to close its temporary context. If cleanup is
        // uncertain, only stop this owned child. This does not prove that the
        // entire Chromium process tree exited; no real profile is in use.
        self.input.take();
        if !matches!(self.wait_for_exit(Duration::from_secs(18)), Ok(Some(_))) {
            let _ = self.child.kill();
            let _ = self.child.wait();
        }
    }
}
