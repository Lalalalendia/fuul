//! Typed browser boundary: no credentials, arbitrary URLs or external HTTP client.
use serde_json::Value;

pub(super) type Result<T> = std::result::Result<T, &'static str>;

#[derive(Debug)]
pub enum Command<'a> {
    Navigate {
        url: &'a str,
        wait: &'static str,
        timeout_ms: u64,
    },
    CurrentUrl,
    /// Adapter must verify the live authenticated site's user identity, not
    /// merely the selected local profile name or a cached cookie.
    AccountId,
    Visible {
        selectors: &'static [&'static str],
    },
    Fill {
        selector: &'static str,
        value: &'a str,
    },
    Select {
        selector: &'static str,
        value: &'static str,
    },
    Checked {
        selector: &'static str,
        checked: bool,
        required: bool,
    },
    Click {
        selectors: &'static [&'static str],
        javascript: bool,
        timeout_ms: u64,
    },
    Wait {
        selector: &'static str,
        state: &'static str,
        timeout_ms: u64,
    },
    WaitChapter {
        book: i64,
        timeout_ms: u64,
    },
    Evaluate {
        script: &'static str,
        argument: Value,
        frame: Option<&'static str>,
    },
    WaitFor {
        script: &'static str,
        argument: Value,
        timeout_ms: u64,
    },
}

/// Synchronous adapter for a dedicated browser worker, not a GUI thread.
/// A successful command means it has completed; missing required controls
/// are errors. WaitFor returns a bool, CurrentUrl/WaitChapter a URL string,
/// AccountId a verified positive integer. No hidden mutation or retry.
pub trait RulatePage {
    fn perform(&mut self, command: Command<'_>) -> std::result::Result<Value, String>;
}

pub(super) fn call(
    page: &mut impl RulatePage,
    command: Command<'_>,
    error: &'static str,
) -> Result<Value> {
    page.perform(command).map_err(|_| error)
}

pub(super) fn unit(
    page: &mut impl RulatePage,
    command: Command<'_>,
    error: &'static str,
) -> Result<()> {
    call(page, command, error)?;
    Ok(())
}

pub(super) fn visible(
    page: &mut impl RulatePage,
    selectors: &'static [&'static str],
) -> Result<bool> {
    call(
        page,
        Command::Visible { selectors },
        "visibility check failed",
    )?
    .as_bool()
    .ok_or("invalid visibility receipt")
}

pub(super) fn click(
    page: &mut impl RulatePage,
    selectors: &'static [&'static str],
    javascript: bool,
) -> Result<()> {
    unit(
        page,
        Command::Click {
            selectors,
            javascript,
            timeout_ms: 25_000,
        },
        "required button unavailable",
    )
}

pub(super) fn wait(
    page: &mut impl RulatePage,
    selector: &'static str,
    state: &'static str,
) -> Result<()> {
    unit(
        page,
        Command::Wait {
            selector,
            state,
            timeout_ms: 25_000,
        },
        "required control unavailable",
    )
}

pub(super) fn navigate(page: &mut impl RulatePage, url: &str, wait: &'static str) -> Result<()> {
    unit(
        page,
        Command::Navigate {
            url,
            wait,
            timeout_ms: 25_000,
        },
        "Rulate navigation failed",
    )
}

pub(super) fn current_url(page: &mut impl RulatePage) -> Result<String> {
    call(page, Command::CurrentUrl, "Rulate URL unavailable")?
        .as_str()
        .map(str::to_owned)
        .ok_or("invalid URL receipt")
}

pub(super) fn book_url(book: i64) -> String {
    format!("https://tl.rulate.ru/book/{book}")
}

pub(super) fn bare_url(url: &str) -> &str {
    url.split(['?', '#'])
        .next()
        .unwrap_or("")
        .trim_end_matches('/')
}

pub(super) fn chapter_id(url: &str, book: i64) -> Option<i64> {
    let base = format!("{}/", book_url(book));
    let id = bare_url(url).strip_prefix(&base)?;
    if id.is_empty() || !id.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    id.parse().ok().filter(|n| *n > 0)
}
