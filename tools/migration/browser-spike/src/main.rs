//! BROWSER-01: isolated browser capability probe. No production profiles or remote sites.
mod comparison;
mod driver_info;
mod worker;
mod publication_fixture;
mod reader_pilot;
mod source_fixture;

use playwright_rs::{ConnectOverCdpOptions, GotoOptions, Page, Playwright, WaitUntil};
use playwright_rs::protocol::BrowserContextOptions;
use std::{error::Error, path::Path, process::Stdio, time::Duration};
use tempfile::tempdir;
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    net::TcpListener,
    process::{Child, Command},
    time::{sleep, timeout},
};

type Result<T> = std::result::Result<T, Box<dyn Error>>;

const READY: &str = r#"<html><head><title>Local fixture</title></head>
<body><h1>Chapter 1</h1><p id="chapter">Synthetic chapter text.</p>
<iframe id="editor" src="/frame"></iframe></body></html>"#;
const BLOCKED: &str = r#"<html><head><title>Access verification required</title></head>
<body><h1>Access verification required</h1>
<p id="chapter">This is not chapter content.</p></body></html>"#;
const DELAYED: &str = r#"<html><head><title>Local fixture</title></head><body>
<script>setTimeout(() => {const p = document.createElement('p'); p.id = 'chapter';
p.textContent = 'Delayed synthetic text.'; document.body.appendChild(p);}, 150);</script>
</body></html>"#;

async fn fixture() -> Result<(String, tokio::task::JoinHandle<()>)> {
    let listener = TcpListener::bind("127.0.0.1:0").await?;
    let origin = format!("http://{}", listener.local_addr()?);
    let task = tokio::spawn(async move {
        while let Ok((mut stream, _)) = listener.accept().await {
            tokio::spawn(async move {
                let mut buf = [0u8; 8192];
                let Ok(Ok(n)) = timeout(Duration::from_secs(3), stream.read(&mut buf)).await else {
                    return;
                };
                let request = String::from_utf8_lossy(&buf[..n]);
                let path = request.split_whitespace().nth(1).unwrap_or("/");
                let (status, body) = match path {
                    "/ready" => ("200 OK", READY),
                    "/blocked" => ("403 Forbidden", BLOCKED),
                    "/verification" => ("200 OK", BLOCKED),
                    "/delayed" => ("200 OK", DELAYED),
                    "/frame" => ("200 OK", "<p id='text'>Editor fixture.</p>"),
                    _ => ("404 Not Found", "Not found"),
                };
                let reply = format!(
                    "HTTP/1.1 {status}\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                    body.len()
                );
                let _ = stream.write_all(reply.as_bytes()).await;
                let _ = stream.shutdown().await;
            });
        }
    });
    Ok((origin, task))
}

async fn navigate(page: &Page, origin: &str, path: &str) -> Result<u16> {
    let url = format!("{origin}{path}");
    let response = page
        .goto(&url, Some(GotoOptions::new().wait_until(WaitUntil::Commit)))
        .await?
        .ok_or("missing navigation response")?;
    page.wait_for_load_state(Some(WaitUntil::DomContentLoaded)).await?;
    assert_eq!(page.url(), url);
    Ok(response.status() as u16)
}

// A deliberately narrow test-fixture contract, NOT a production Cloudflare detector.
// A denied or ambiguous page cannot be reported as successfully collected content.
async fn read_fixture(page: &Page, status: u16) -> Result<Option<String>> {
    if status != 200 || page.title().await? == "Access verification required" {
        return Ok(None);
    }
    let text = page.locator("#chapter").inner_text().await?;
    Ok(Some(text))
}

async fn navigation_and_storage(pw: &Playwright, origin: &str) -> Result<()> {
    let profile = tempdir()?;
    let path = profile.path().to_str().ok_or("non-UTF-8 test profile")?;
    let options = BrowserContextOptions::builder().headless(true).build();
    let context = pw.chromium().launch_persistent_context_with_options(path, options).await?;
    let result: Result<()> = async {
        let page = context.new_page().await?;
        let status = navigate(&page, origin, "/ready").await?;
        assert_eq!(read_fixture(&page, status).await?.as_deref(), Some("Synthetic chapter text."));
        assert!(page.content().await?.contains("Synthetic chapter text."));
        assert_eq!(page.frame_locator("#editor").locator("#text").inner_text().await?, "Editor fixture.");

        let status = navigate(&page, origin, "/delayed").await?;
        assert_eq!(read_fixture(&page, status).await?.as_deref(), Some("Delayed synthetic text."));

        let status = navigate(&page, origin, "/blocked").await?;
        assert_eq!(status, 403);
        assert!(page.content().await?.contains("This is not chapter content."));
        assert!(read_fixture(&page, status).await?.is_none());

        let status = navigate(&page, origin, "/verification").await?;
        assert_eq!(status, 200);
        assert!(read_fixture(&page, status).await?.is_none());

        navigate(&page, origin, "/ready").await?;
        let _: String = page.evaluate("() => { localStorage.setItem('fuul-test', 'local-only'); return localStorage.getItem('fuul-test'); }", ()).await?;
        let _: String = page.evaluate("() => { document.cookie = 'fuul-test=local-only; Max-Age=3600; Path=/'; return document.cookie; }", ()).await?;
        let second = context.new_page().await?;
        navigate(&second, origin, "/ready").await?;
        second.close().await?;
        assert!(second.is_closed());
        assert!(!page.is_closed());
        Ok(())
    }.await;
    context.close().await?;
    result?;
    println!("PASS navigation, frame, delayed DOM, denied-page rejection, tab lifecycle");

    let options = BrowserContextOptions::builder().headless(true).build();
    let context = pw.chromium().launch_persistent_context_with_options(path, options).await?;
    let result: Result<()> = async {
        let page = context.new_page().await?;
        navigate(&page, origin, "/ready").await?;
        let saved: String = page.evaluate("() => localStorage.getItem('fuul-test')", ()).await?;
        let cookie: String = page.evaluate("() => document.cookie", ()).await?;
        assert_eq!(saved, "local-only");
        assert!(cookie.contains("fuul-test=local-only"));
        Ok(())
    }.await;
    context.close().await?;
    result?;

    let other = tempdir()?;
    let path = other.path().to_str().ok_or("non-UTF-8 test profile")?;
    let options = BrowserContextOptions::builder().headless(true).build();
    let context = pw.chromium().launch_persistent_context_with_options(path, options).await?;
    let result: Result<()> = async {
        let page = context.new_page().await?;
        navigate(&page, origin, "/ready").await?;
        let saved: Option<String> = page.evaluate("() => localStorage.getItem('fuul-test')", ()).await?;
        let cookie: String = page.evaluate("() => document.cookie", ()).await?;
        assert!(saved.is_none());
        assert!(!cookie.contains("fuul-test="));
        Ok(())
    }.await;
    context.close().await?;
    result?;
    println!("PASS profile persistence and isolation");
    Ok(())
}

async fn devtools_port(profile: &Path, child: &mut Child) -> Result<u16> {
    timeout(Duration::from_secs(20), async {
        loop {
            if let Some(status) = child.try_wait()? {
                return Err(format!("owned Chromium exited before CDP was ready: {status}").into());
            }
            if let Ok(value) = std::fs::read_to_string(profile.join("DevToolsActivePort")) {
                if let Some(port) = value.lines().next().and_then(|line| line.parse::<u16>().ok()) {
                    if port != 0 {
                        return Ok(port);
                    }
                }
            }
            sleep(Duration::from_millis(100)).await;
        }
    }).await?
}

async fn cdp_attach(pw: &Playwright, origin: &str) -> Result<()> {
    let profile = tempdir()?;
    let browser_type = pw.chromium();
    let selected = std::env::var_os("FUUL_SPIKE_CDP_CHROME");
    let executable = selected.as_deref().unwrap_or_else(|| std::ffi::OsStr::new(browser_type.executable_path()));
    let stderr_path = profile.path().join("chromium-stderr.txt");
    let stderr = std::fs::File::create(&stderr_path)?;
    println!("CDP executable: {}", std::path::Path::new(executable).display());
    let mut child = Command::new(executable)
        .arg("--headless=new")
        .arg("--remote-debugging-address=127.0.0.1")
        .arg("--remote-debugging-port=0")
        .arg(format!("--user-data-dir={}", profile.path().display()))
        .arg("about:blank")
        .stdout(Stdio::null())
        .stderr(Stdio::from(stderr))
        .kill_on_drop(true)
        .spawn()?;
    let result: Result<()> = async {
        let port = devtools_port(profile.path(), &mut child).await?;
        let endpoint = format!("http://127.0.0.1:{port}");
        let browser = pw.chromium()
            .connect_over_cdp(&endpoint, Some(ConnectOverCdpOptions::new()))
            .await?;
        let contexts = browser.contexts();
        let context = contexts.first().ok_or("missing CDP context")?;
        let page = context.new_page().await?;
        let status = navigate(&page, origin, "/ready").await?;
        assert_eq!(read_fixture(&page, status).await?.as_deref(), Some("Synthetic chapter text."));
        page.close().await?;
        browser.close().await?;
        Ok(())
    }.await;
    if child.try_wait()?.is_none() {
        child.kill().await?;
    }
    if result.is_err() {
        let bytes = std::fs::read(&stderr_path)?;
        let tail = &bytes[bytes.len().saturating_sub(16384)..];
        eprintln!("CDP process stderr (last 16 KiB):\n{}", String::from_utf8_lossy(tail));
    }
    result?;
    println!("PASS CDP attach to an owned disposable Chromium process");
    Ok(())
}

async fn probe() -> Result<()> {
    let (origin, server) = fixture().await?;
    let pw = Playwright::launch().await?;
    let result = async {
        navigation_and_storage(&pw, &origin).await?;
        cdp_attach(&pw, &origin).await?;
        Ok(())
    }.await;
    server.abort();
    result
}

#[tokio::main]
async fn main() -> Result<()> {
    match std::env::args().nth(1).as_deref() {
        Some("install") => {
            if std::env::args().any(|arg| arg == "--with-deps") {
                playwright_rs::install_browsers_with_deps(Some(&["chromium"])).await?;
            } else {
                playwright_rs::install_browsers(Some(&["chromium"])).await?;
            }
            Ok(())
        }
        Some("driver-info") => driver_info::report(),
        Some("probe") => timeout(Duration::from_secs(120), probe()).await?,
        Some("compare") => {
            let origin = std::env::args().nth(2).ok_or("missing fixture origin")?;
            timeout(Duration::from_secs(90), comparison::run(&origin)).await?
        }
        Some("worker") => {
            let origin = std::env::args().nth(2).ok_or("missing fixture origin")?;
            worker::run(&origin).await
        }
        Some("worker-profile") => {
            let origin = std::env::args().nth(2).ok_or("missing fixture origin")?;
            let path = std::env::args_os().nth(3).ok_or("missing fixture profile")?;
            worker::run_existing_fixture(&origin, std::path::Path::new(&path)).await
        }
        Some("reader-pilot") => {
            let url = std::env::args().nth(2).ok_or("missing public chapter URL")?;
            if std::env::args().nth(3).as_deref() != Some("--allow-public-read") {
                return Err("explicit public read approval required".into());
            }
            reader_pilot::run(&url, None).await
        }
        Some("reader-pilot-fixture") => {
            let url = std::env::args().nth(2).ok_or("missing fixture chapter URL")?;
            let origin = std::env::args().nth(3).ok_or("missing fixture origin")?;
            reader_pilot::run(&url, Some(&origin)).await
        }
        Some("cdp") => timeout(Duration::from_secs(60), async {
            let (origin, server) = fixture().await?;
            let pw = Playwright::launch().await?;
            let result = cdp_attach(&pw, &origin).await;
            server.abort();
            result
        }).await?,
        _ => Err("expected install [--with-deps], probe, cdp, compare, worker, worker-profile, reader-pilot, or reader-pilot-fixture".into()),
    }
}
