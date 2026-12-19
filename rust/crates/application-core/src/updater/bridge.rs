//! Fixed local JSONL protocol for the Qt update dialog. No apply command,
//! caller-supplied path, version floor, URL, key, credential or package bytes.
use super::manifest::Version;
use std::io::{BufRead, Read, Write};
use tokio::sync::{mpsc, oneshot};

pub(super) mod portable;
mod session;
mod wire;

pub use portable::prepared_launch;
use session::Session;
use wire::{Command, Request, Response};

type Result<T> = std::result::Result<T, String>;
const MAX_LINE: u64 = 4096;

struct Work {
    request: Request,
    reply: oneshot::Sender<Response>,
}

fn read_request(input: &mut impl BufRead, last: &mut u32) -> Result<Option<Request>> {
    let mut line = Vec::new();
    let count = input
        .take(MAX_LINE + 1)
        .read_until(b'\n', &mut line)
        .map_err(|error| error.to_string())?;
    if count == 0 {
        return Ok(None);
    }
    if count as u64 > MAX_LINE || line.last() != Some(&b'\n') {
        return Err("invalid or oversized update request frame".into());
    }
    let request = wire::parse(&line, *last)?;
    *last = request.id;
    Ok(Some(request))
}

fn exchange(
    input: &mut impl BufRead,
    output: &mut impl Write,
    sender: &mpsc::Sender<Work>,
) -> Result<()> {
    let mut last = 0;
    while let Some(request) = read_request(input, &mut last)? {
        let closing = request.op == Command::Close;
        let (reply, receive) = oneshot::channel();
        sender
            .blocking_send(Work { request, reply })
            .map_err(|_| "update worker stopped")?;
        let response = receive
            .blocking_recv()
            .map_err(|_| "update worker did not reply")?;
        serde_json::to_writer(&mut *output, &response).map_err(|error| error.to_string())?;
        output
            .write_all(b"\n")
            .and_then(|_| output.flush())
            .map_err(|error| error.to_string())?;
        if closing {
            return Ok(());
        }
    }
    Ok(())
}

async fn worker(mut receiver: mpsc::Receiver<Work>, current: Version) {
    let mut session = Session::new(current);
    loop {
        tokio::select! {
            result = session.poll_active() => {
                let _ = result;
                session.clear_active();
            }
            work = receiver.recv() => {
                let Some(work) = work else { break; };
                let closing = work.request.op == Command::Close;
                let response = session.dispatch(work.request).await;
                if work.reply.send(response).is_err() || closing {
                    break;
                }
            }
        }
    }
}

/// A dedicated runtime continuously drives the updater even while the GUI
/// sends no requests. EOF, framing failure and close drop the active future.
/// Call on the synchronous child-process main thread, never the Qt thread.
pub fn run_desktop_bridge(mut input: impl BufRead, mut output: impl Write) -> Result<()> {
    // The release build pins the same version into Qt and the Rust bridge.
    // No runtime caller or JSON request may override the installed identity.
    let current = Version::parse(
        option_env!("FUUL_DESKTOP_BUILD_VERSION").unwrap_or(env!("CARGO_PKG_VERSION")),
    )?;
    let (sender, receiver) = mpsc::channel(1);
    let worker = std::thread::Builder::new()
        .name("fuul-update-runtime".into())
        .spawn(move || {
            let runtime = tokio::runtime::Builder::new_current_thread()
                .enable_all()
                .build()
                .map_err(|error| error.to_string())?;
            runtime.block_on(worker(receiver, current));
            Ok::<(), String>(())
        })
        .map_err(|error| error.to_string())?;
    let result = exchange(&mut input, &mut output, &sender);
    drop(sender);
    let joined = worker.join().map_err(|_| "update worker panicked")?;
    result.and(joined)
}

#[cfg(test)]
mod tests {
    use super::{read_request, run_desktop_bridge};
    use std::io::Cursor;

    #[cfg(not(feature = "stable-updater"))]
    #[test]
    fn production_bridge_hold_and_fixed_command_contract() {
        let commands = b"{\"protocol\":1,\"id\":1,\"op\":\"status\"}\n{\"protocol\":1,\"id\":2,\"op\":\"check\"}\n{\"protocol\":1,\"id\":3,\"op\":\"status\"}\n{\"protocol\":1,\"id\":4,\"op\":\"close\"}\n";
        let mut output = Vec::new();
        run_desktop_bridge(Cursor::new(commands), &mut output).unwrap();
        let replies: Vec<serde_json::Value> = std::str::from_utf8(&output)
            .unwrap()
            .lines()
            .map(|line| serde_json::from_str(line).unwrap())
            .collect();
        assert_eq!(replies.len(), 4);
        assert_eq!(replies[0]["status"]["state"], "idle");
        assert_eq!(replies[0]["channel_ready"], false);
        assert_eq!(replies[0]["install_supported"], false);
        assert_eq!(replies[1]["ok"], false);
        assert_eq!(replies[1]["status"]["state"], "failed");
        assert_eq!(replies[2]["status"]["state"], "failed");
        assert_eq!(replies[3]["closed"], true);
    }

    #[cfg(feature = "stable-updater")]
    #[test]
    fn stable_bridge_reports_activation_without_network() {
        let commands = b"{\"protocol\":1,\"id\":1,\"op\":\"status\"}\n{\"protocol\":1,\"id\":2,\"op\":\"close\"}\n";
        let mut output = Vec::new();
        run_desktop_bridge(Cursor::new(commands), &mut output).unwrap();
        let replies: Vec<serde_json::Value> = std::str::from_utf8(&output)
            .unwrap()
            .lines()
            .map(|line| serde_json::from_str(line).unwrap())
            .collect();
        assert_eq!(replies.len(), 2);
        assert_eq!(
            replies[0]["channel_ready"],
            crate::updater::channel_ready()
        );
        assert_eq!(replies[0]["status"]["state"], "idle");
        assert_eq!(replies[1]["closed"], true);
    }

    #[test]
    fn invalid_frames_and_nonmonotonic_ids_are_rejected() {
        for bad in [
            "{\"protocol\":1,\"id\":1,\"op\":\"install\"}\n",
            "{\"protocol\":1,\"id\":1,\"op\":\"check\",\"url\":\"https://example.invalid\"}\n",
            "{\"protocol\":2,\"id\":1,\"op\":\"status\"}\n",
            "{\"protocol\":1,\"id\":1,\"id\":2,\"op\":\"status\"}\n",
            "{\"protocol\":1,\"id\":0,\"op\":\"status\"}\n",
            "{\"protocol\":1,\"id\":1,\"op\":\"status\"}",
        ] {
            assert!(
                read_request(&mut Cursor::new(bad), &mut 0).is_err(),
                "{bad}"
            );
        }
        let mut last = 0;
        let line = b"{\"protocol\":1,\"id\":7,\"op\":\"status\"}\n";
        assert!(read_request(&mut Cursor::new(line), &mut last)
            .unwrap()
            .is_some());
        assert!(read_request(&mut Cursor::new(line), &mut last).is_err());
        assert!(read_request(&mut Cursor::new(vec![b'x'; 4097]), &mut 0).is_err());
    }
}
