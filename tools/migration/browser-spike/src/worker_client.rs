//! Rust-to-Rust child-process transport probe; no Python runtime in the worker.
use super::{Result, worker::{MAX_LINE, PROTOCOL, validate_origin}};
use serde_json::{Value, json};
use std::{process::Stdio, time::Duration};
use tokio::{
    io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader},
    process::{Child, ChildStdin, ChildStdout, Command},
    time::timeout,
};

struct Client {
    child: Child,
    input: ChildStdin,
    output: BufReader<ChildStdout>,
    next_id: u64,
    failed: bool,
}

impl Client {
    async fn launch(origin: &str) -> Result<Self> {
        validate_origin(origin)?;
        let mut child = Command::new(std::env::current_exe()?)
            .args(["worker", origin])
            .stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::inherit())
            .kill_on_drop(true).spawn()?;
        let input = child.stdin.take().ok_or("missing worker stdin")?;
        let output = BufReader::new(child.stdout.take().ok_or("missing worker stdout")?);
        let mut client = Self { child, input, output, next_id: 1, failed: false };
        if client.read().await? != json!({"protocol":PROTOCOL,"ready":true}) {
            return Err("worker handshake mismatch".into());
        }
        Ok(client)
    }

    async fn read(&mut self) -> Result<Value> {
        let mut line = Vec::new();
        let mut limited = (&mut self.output).take(MAX_LINE + 1);
        let n = timeout(Duration::from_secs(25), limited.read_until(b'\n', &mut line)).await??;
        if n == 0 || n as u64 > MAX_LINE || line.last() != Some(&b'\n') {
            return Err("worker response framing failed".into());
        }
        Ok(serde_json::from_slice(&line)?)
    }

    async fn send(&mut self, mut request: Value) -> Result<Value> {
        if self.failed { return Err("worker session faulted".into()); }
        let id = self.next_id;
        self.next_id = id.checked_add(1).ok_or("request id overflow")?;
        request["id"] = json!(id);
        request["protocol"] = json!(PROTOCOL);
        // Any partial send, timeout, bad reply, or fatal outcome poisons the client.
        self.failed = true;
        let mut bytes = serde_json::to_vec(&request)?;
        bytes.push(b'\n');
        if bytes.len() as u64 > MAX_LINE { return Err("oversized request".into()); }
        timeout(Duration::from_secs(5), self.input.write_all(&bytes)).await??;
        timeout(Duration::from_secs(5), self.input.flush()).await??;
        let reply = self.read().await?;
        if reply["id"] != id || reply.get("fatal").is_some() || reply.get("result").is_none() {
            return Err("worker result not confirmed".into());
        }
        self.failed = false;
        Ok(reply["result"].clone())
    }

    async fn close(mut self) -> Result<()> {
        if self.send(json!({"op":"close"})).await? != json!({"closed":true}) {
            return Err("worker shutdown not confirmed".into());
        }
        drop(self.input);
        if !timeout(Duration::from_secs(10), self.child.wait()).await??.success() {
            return Err("worker exit not confirmed".into());
        }
        Ok(())
    }
}

async fn expect(client: &mut Client, request: Value, wanted: Value) -> Result<()> {
    let value = client.send(request).await?;
    if value != wanted {
        return Err(format!("fixture response mismatch: expected {wanted}; got {value}").into());
    }
    Ok(())
}

pub(super) async fn probe(origin: &str) -> Result<()> {
    let mut c = Client::launch(origin).await?;
    expect(&mut c,json!({"op":"navigate","path":"/ready"}),json!({"status":200,"path":"/ready","outcome":"ready"})).await?;
    expect(&mut c,json!({"op":"read"}),json!({"text":"Synthetic chapter."})).await?;
    expect(&mut c,json!({"op":"navigate","path":"/denied"}),json!({"status":403,"path":"/denied","outcome":"denied"})).await?;
    expect(&mut c,json!({"op":"read"}),json!({"error":"access_not_confirmed"})).await?;
    expect(&mut c,json!({"op":"prepare"}),json!({"error":"form_not_confirmed"})).await?;
    expect(&mut c,json!({"op":"navigate","path":"/verification"}),json!({"status":200,"path":"/verification","outcome":"verification"})).await?;
    expect(&mut c,json!({"op":"read"}),json!({"error":"access_not_confirmed"})).await?;
    expect(&mut c,json!({"op":"navigate","path":"https://example.invalid/"}),json!({"error":"path_not_allowed"})).await?;
    expect(&mut c,json!({"op":"navigate","path":"/form"}),json!({"status":200,"path":"/form","outcome":"ready"})).await?;
    expect(&mut c,json!({"op":"fill_title","text":"Local \u{4e66}\u{1f642}"}),json!({"value":"Local \u{4e66}\u{1f642}"})).await?;
    expect(&mut c,json!({"op":"checked","value":true}),json!({"value":true})).await?;
    expect(&mut c,json!({"op":"checked","value":false}),json!({"value":false})).await?;
    expect(&mut c,json!({"op":"select","value":"member"}),json!({"value":"member"})).await?;
    expect(&mut c,json!({"op":"editor","text":"Text \u{4e66}\u{1f642}"}),json!({"value":"Text \u{4e66}\u{1f642}"})).await?;
    expect(&mut c,json!({"op":"editor","text":"unexpected"}),json!({"error":"editor_not_empty"})).await?;
    expect(&mut c,json!({"op":"frame","text":"Frame draft"}),json!({"value":"Frame draft"})).await?;
    expect(&mut c,json!({"op":"prepare"}),json!({"count":1,"receipt":"Local draft prepared."})).await?;
    expect(&mut c,json!({"op":"prepare"}),json!({"error":"action_already_attempted"})).await?;
    expect(&mut c,json!({"op":"unknown"}),json!({"error":"unknown_operation"})).await?;
    c.close().await?;
    println!("PASS worker handshake, 19 command responses, confirmed shutdown");
    Ok(())
}
