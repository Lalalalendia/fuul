//! Launch an explicitly selected ChromeDriver on an OS-assigned loopback port.
use std::{
    io::{BufRead, BufReader},
    path::Path,
    process::{Child, Command, Stdio},
    sync::mpsc::{self, Receiver},
    thread,
    time::{Duration, Instant},
};

type Result<T> = std::result::Result<T, String>;

pub(super) struct DriverProcess {
    child: Child,
    ready: Receiver<u16>,
}

fn ready_port(line: &str) -> Option<u16> {
    let line = line.trim();
    let port = line
        .strip_prefix("ChromeDriver was started successfully on port ")?
        .trim_end_matches('.');
    port.parse().ok().filter(|n| *n > 0)
}

impl DriverProcess {
    pub fn start(binary: &Path) -> Result<Self> {
        let mut child = Command::new(binary)
            .arg("--port=0")
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .map_err(|_| "cannot launch ChromeDriver")?;
        let stdout = child
            .stdout
            .take()
            .ok_or("ChromeDriver startup output unavailable")?;
        let (tx, ready) = mpsc::sync_channel(1);
        thread::spawn(move || {
            // Drain the pipe after readiness without logging URLs, cookies or payloads.
            for line in BufReader::new(stdout)
                .lines()
                .map_while(std::result::Result::ok)
            {
                if let Some(port) = ready_port(&line) {
                    let _ = tx.try_send(port);
                }
            }
        });
        Ok(Self { child, ready })
    }

    pub fn ready(&mut self, timeout: Duration) -> Result<u16> {
        let start = Instant::now();
        while start.elapsed() < timeout {
            if self
                .child
                .try_wait()
                .map_err(|_| "cannot inspect ChromeDriver")?
                .is_some()
            {
                return Err("ChromeDriver exited before startup".into());
            }
            match self.ready.recv_timeout(Duration::from_millis(100)) {
                Ok(port) => return Ok(port),
                Err(mpsc::RecvTimeoutError::Disconnected) => {
                    return Err("ChromeDriver startup output closed".into())
                }
                Err(mpsc::RecvTimeoutError::Timeout) => {}
            }
        }
        Err("ChromeDriver startup timeout".into())
    }

    pub fn stop(&mut self) -> Result<()> {
        if self
            .child
            .try_wait()
            .map_err(|_| "cannot inspect owned ChromeDriver")?
            .is_none()
        {
            self.child
                .kill()
                .map_err(|_| "cannot stop owned ChromeDriver")?;
            self.child
                .wait()
                .map_err(|_| "cannot reap owned ChromeDriver")?;
        }
        Ok(())
    }
}

impl Drop for DriverProcess {
    fn drop(&mut self) {
        let _ = self.stop();
    }
}

#[cfg(test)]
mod tests {
    use super::ready_port;
    #[test]
    fn only_success_line_is_a_port_receipt() {
        assert_eq!(ready_port("Starting ChromeDriver 1 on port 0"), None);
        assert_eq!(
            ready_port("ChromeDriver was started successfully on port 4567."),
            Some(4567)
        );
        assert_eq!(
            ready_port("ChromeDriver was started successfully on port 0."),
            None
        );
        assert_eq!(
            ready_port("ChromeDriver was started successfully on port 65536."),
            None
        );
    }
}
