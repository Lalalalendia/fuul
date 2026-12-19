//! Candidate local stdio browser worker. Fixture-only capability boundary.
//! No production profile path, remote URL, credentials, or arbitrary scripts.
use super::Result;
use playwright_rs::{GotoOptions, Page, Playwright, WaitUntil};
use playwright_rs::protocol::BrowserContextOptions;
use serde_json::{Value, json};
use std::io::{self, BufRead, Read, Write};
use std::path::Path;
use std::time::Duration;
use tempfile::tempdir;
use tokio::time::timeout;

pub(crate) const MAX_LINE: u64 = 1_048_576;
pub(crate) const PROTOCOL: u64 = 1;

pub(crate) fn validate_origin(origin: &str) -> Result<()> {
    let port = origin.strip_prefix("http://127.0.0.1:")
        .ok_or("fixture must be loopback")?.parse::<u16>()?;
    if port == 0 || origin != format!("http://127.0.0.1:{port}") {
        return Err("invalid loopback origin".into());
    }
    Ok(())
}

fn allowed_path(path: &str) -> bool {
    matches!(path, "/ready" | "/delayed" | "/empty" | "/form" | "/denied"
        | "/verification" | "/rate-limit" | "/unavailable" | "/redirect" | "/denied-redirect")
}

struct Session<'a> {
    page: &'a Page,
    origin: &'a str,
    approved: Option<String>,
    prepare_attempted: bool,
}

impl Session<'_> {
    async fn scope(&self, form: bool) -> Result<bool> {
        let same_page = self.approved.as_ref().is_some_and(|url| {
            self.page.url() == *url && (!form || url == &format!("{}/form", self.origin))
        });
        Ok(same_page && self.page.title().await? != "Access verification required")
    }

    async fn navigate(&mut self, path: &str) -> Result<Value> {
        self.approved = None;
        self.prepare_attempted = false;
        let response = self.page.goto(
            &format!("{}{path}", self.origin),
            Some(GotoOptions::new().wait_until(WaitUntil::DomContentLoaded)),
        ).await?.ok_or("missing navigation response")?;
        let status = response.status();
        let url = self.page.url();
        let final_path = url.strip_prefix(self.origin).ok_or("unexpected origin")?;
        if !allowed_path(final_path) {
            return Err("unexpected fixture path".into());
        }
        let title = self.page.title().await?;
        let outcome = if status != 200 {
            "denied"
        } else if title == "Access verification required" {
            "verification"
        } else {
            self.approved = Some(url.clone());
            "ready"
        };
        Ok(json!({"status":status,"path":final_path,"outcome":outcome}))
    }

    // Only the fixed local fixture controls are dispatched by protocol v1.
    async fn action(&mut self, request: &Value) -> Result<Value> {
        let op = request["op"].as_str().ok_or("missing operation")?;
        if op == "publication_fixture" {
            self.approved = None;
            self.prepare_attempted = false;
            return super::publication_fixture::perform(self.page, self.origin, request).await;
        }
        if op == "source_chapter" {
            self.approved = None;
            self.prepare_attempted = false;
            return super::source_fixture::collect(self.page, self.origin, request).await;
        }
        if op == "navigate" {
            let path = request["path"].as_str().ok_or("missing path")?;
            if !allowed_path(path) {
                self.approved = None;
                return Ok(json!({"error":"path_not_allowed"}));
            }
            return self.navigate(path).await;
        }
        if matches!(op, "fixture_session_read" | "fixture_session_update") {
            if !self.scope(false).await? || self.page.url() != format!("{}/ready", self.origin) {
                return Ok(json!({"error":"session_fixture_not_confirmed"}));
            }
            if op == "fixture_session_update" {
                let value = request["value"].as_str().ok_or("missing fixture session value")?;
                if !matches!(value, "rust-a" | "rust-b") {
                    return Ok(json!({"error":"fixture_value_not_allowed"}));
                }
                let _: () = self.page.evaluate(
                    "(value) => { localStorage.setItem('fuul-profile-test', value); document.cookie = 'fuul-profile-test=' + value + '; Max-Age=3600; Path=/'; }",
                    value,
                ).await?;
            }
            let receipt: Value = self.page.evaluate(
                "() => ({local: localStorage.getItem('fuul-profile-test'), cookie: document.cookie.split('; ').find(s => s.startsWith('fuul-profile-test='))?.split('=')[1] ?? null})",
                (),
            ).await?;
            return Ok(receipt);
        }
        if op == "read" {
            if !self.scope(false).await? {
                return Ok(json!({"error":"access_not_confirmed"}));
            }
            let chapter = self.page.locator("#chapter");
            if chapter.count().await? == 0 {
                return Ok(json!({"text":null}));
            }
            return Ok(json!({"text":chapter.inner_text().await?}));
        }
        if !matches!(op, "fill_title" | "checked" | "select" | "editor" | "frame" | "prepare") {
            return Ok(json!({"error":"unknown_operation"}));
        }
        if !self.scope(true).await? {
            return Ok(json!({"error":"form_not_confirmed"}));
        }
        match op {
            "fill_title" | "frame" => {
                let text = request["text"].as_str().ok_or("missing text")?;
                let locator = if op == "frame" {
                    self.page.frame_locator("#editor").locator("#frame-input")
                } else {
                    self.page.locator("#title")
                };
                locator.fill(text, None).await?;
                Ok(json!({"value":locator.input_value(None).await?}))
            }
            "checked" => {
                let wanted = request["value"].as_bool().ok_or("missing bool")?;
                let locator = self.page.locator("#paid");
                if wanted { locator.check(None).await?; } else { locator.uncheck(None).await?; }
                Ok(json!({"value":locator.is_checked().await?}))
            }
            "select" => {
                let value = request["value"].as_str().ok_or("missing selection")?;
                if !matches!(value, "free" | "member") {
                    return Ok(json!({"error":"selection_not_allowed"}));
                }
                let locator = self.page.locator("#level");
                locator.select_option(value, None).await?;
                Ok(json!({"value":locator.input_value(None).await?}))
            }
            "editor" => {
                let text = request["text"].as_str().ok_or("missing text")?;
                let editor = self.page.locator("#editable");
                if !editor.inner_text().await?.is_empty() {
                    return Ok(json!({"error":"editor_not_empty"}));
                }
                editor.click(None).await?;
                self.page.keyboard().insert_text(text).await?;
                Ok(json!({"value":editor.inner_text().await?}))
            }
            "prepare" => {
                if self.prepare_attempted {
                    return Ok(json!({"error":"action_already_attempted"}));
                }
                self.prepare_attempted = true;
                self.page.locator("#prepare").click(None).await?;
                let count: i32 = self.page.evaluate("() => window.localPrepareCount", ()).await?;
                let receipt = self.page.locator("#receipt").inner_text().await?;
                Ok(json!({"count":count,"receipt":receipt}))
            }
            _ => unreachable!(),
        }
    }
}

fn reply(output: &mut impl Write, value: &Value) -> Result<()> {
    let bytes = serde_json::to_vec(value)?;
    if bytes.len() as u64 >= MAX_LINE {
        return Err("oversized worker reply".into());
    }
    output.write_all(&bytes)?;
    output.write_all(b"\n")?;
    output.flush()?;
    Ok(())
}

async fn serve(page: &Page, origin: &str) -> Result<Option<u64>> {
    let stdin = io::stdin();
    let mut input = stdin.lock();
    let stdout = io::stdout();
    let mut output = stdout.lock();
    let mut session = Session { page, origin, approved: None, prepare_attempted: false };
    reply(&mut output, &json!({"protocol":PROTOCOL,"ready":true}))?;
    let mut last_id = 0u64;
    loop {
        let mut line = Vec::new();
        let n = (&mut input).take(MAX_LINE + 1).read_until(b'\n', &mut line)?;
        if n == 0 {
            eprintln!("FUUL_WORKER_PHASE stdin_eof");
            return Ok(None);
        }
        if n as u64 > MAX_LINE || line.last() != Some(&b'\n') {
            return Err("invalid worker request framing".into());
        }
        let request: Value = serde_json::from_slice(&line)?;
        let id = request["id"].as_u64().ok_or("missing request id")?;
        if request["protocol"] != PROTOCOL || id <= last_id {
            return Err("invalid protocol or repeated request id".into());
        }
        last_id = id;
        if request["op"] == "close" {
            eprintln!("FUUL_WORKER_PHASE close_requested");
            return Ok(Some(id));
        }
        let result = timeout(Duration::from_secs(8), session.action(&request)).await;
        match result {
            Ok(Ok(value)) => reply(&mut output, &json!({"id":id,"result":value}))?,
            // Unknown outcome is fatal. Do not retry or continue on this page.
            _ => {
                reply(&mut output, &json!({"id":id,"fatal":"operation_failed_or_timed_out"}))?;
                return Err("worker action not confirmed".into());
            }
        }
    }
}

pub(super) async fn run(origin: &str) -> Result<()> {
    validate_origin(origin)?;
    let profile = tempdir()?;
    run_profile(origin, profile.path()).await
}

pub(super) async fn run_existing_fixture(origin: &str, profile: &Path) -> Result<()> {
    validate_origin(origin)?;
    let parent = profile.parent().ok_or("missing fixture parent")?;
    if !profile.is_absolute()
        || std::fs::symlink_metadata(profile)?.file_type().is_symlink()
        || std::fs::read(parent.join(".fuul-browser-fixture"))? != b"disposable\n"
    {
        return Err("refusing non-fixture profile".into());
    }
    let marker: Value = serde_json::from_slice(&std::fs::read(profile.join(".my_project_profile.json"))?)?;
    let lock: Value = serde_json::from_slice(&std::fs::read(profile.join(".lock"))?)?;
    if marker["schema"] != 1 || marker["account_id"].as_i64().is_none_or(|id| id <= 0)
        || lock["owner"] != "fuul-rust"
    {
        return Err("fixture profile ownership not confirmed".into());
    }
    run_profile(origin, profile).await
}

async fn run_profile(origin: &str, profile: &Path) -> Result<()> {
    // Diagnostic phases go to stderr, never into the JSON protocol.
    // The total startup budget matches the client's 60-second handshake.
    eprintln!("FUUL_WORKER_PHASE driver_start");
    let pw = timeout(Duration::from_secs(25), Playwright::launch()).await
        .map_err(|_| "Playwright driver startup timed out")??;
    eprintln!("FUUL_WORKER_PHASE driver_ready");
    let path = profile.to_str().ok_or("non-UTF-8 profile")?;
    let options = BrowserContextOptions::builder()
        .channel("chrome".to_owned()).headless(true).chromium_sandbox(true).build();
    eprintln!("FUUL_WORKER_PHASE context_start");
    let context = timeout(
        Duration::from_secs(25),
        pw.chromium().launch_persistent_context_with_options(path, options),
    ).await.map_err(|_| "Chrome persistent context startup timed out")??;
    eprintln!("FUUL_WORKER_PHASE context_ready");
    let result = async {
        let page = timeout(Duration::from_secs(10), context.new_page()).await
            .map_err(|_| "Chrome page startup timed out")??;
        eprintln!("FUUL_WORKER_PHASE page_ready");
        serve(&page, origin).await
    }.await;
    eprintln!("FUUL_WORKER_PHASE context_close");
    timeout(Duration::from_secs(15), context.close()).await
        .map_err(|_| "Chrome context shutdown timed out")??;
    eprintln!("FUUL_WORKER_PHASE context_closed");
    if let Some(id) = result? {
        reply(&mut io::stdout().lock(), &json!({"id":id,"result":{"closed":true}}))?;
    }
    eprintln!("FUUL_WORKER_PHASE protocol_finished");
    Ok(())
}
