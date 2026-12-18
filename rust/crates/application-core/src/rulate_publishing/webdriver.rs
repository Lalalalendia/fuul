//! Concrete Rulate command adapter. Keep the generic WebDriver transport reusable.
mod controls;
pub(super) mod dom;
mod evaluate;

use super::browser::{chapter_id, Command, RulatePage};
use crate::browser_runtime::WebDriver;
use serde_json::{json, Value};
use std::time::{Duration, Instant};

type Result<T> = std::result::Result<T, String>;

pub struct RulateBrowser<'a> {
    page: &'a mut WebDriver,
    book: i64,
    site_user: i64,
    stop: &'a dyn Fn() -> bool,
}

impl<'a> RulateBrowser<'a> {
    pub fn new(
        page: &'a mut WebDriver,
        book: i64,
        site_user: i64,
        stop: &'a dyn Fn() -> bool,
    ) -> Result<Self> {
        if book <= 0 || site_user <= 0 {
            return Err("invalid Rulate browser scope".into());
        }
        Ok(Self {
            page,
            book,
            site_user,
            stop,
        })
    }

    fn check(&self) -> Result<()> {
        if (self.stop)() {
            return Err("browser operation stopped".into());
        }
        Ok(())
    }

    fn origin(&self) -> Result<()> {
        self.check()?;
        if !self.page.url()?.starts_with("https://tl.rulate.ru/") {
            return Err("unexpected Rulate origin".into());
        }
        Ok(())
    }

    fn poll<T>(
        &self,
        timeout_ms: u64,
        mut read: impl FnMut() -> Result<Option<T>>,
    ) -> Result<Option<T>> {
        let start = Instant::now();
        let limit = Duration::from_millis(timeout_ms.min(60_000));
        loop {
            self.check()?;
            if let Some(value) = read()? {
                return Ok(Some(value));
            }
            if start.elapsed() >= limit {
                return Ok(None);
            }
            std::thread::sleep(
                Duration::from_millis(100).min(limit.saturating_sub(start.elapsed())),
            );
        }
    }

    fn navigate(&self, url: &str, timeout: u64) -> Result<Value> {
        self.check()?;
        let base = format!("https://tl.rulate.ru/book/{}", self.book);
        if url != base && !url.strip_prefix(&base).is_some_and(valid_book_suffix) {
            return Err("Rulate navigation outside selected book".into());
        }
        self.page.navigate(url, timeout)?;
        self.origin()?;
        Ok(Value::Null)
    }

    /// Open the book in the visible browser and wait for manual login.
    /// A positively identified wrong account is an immediate blocker.
    pub fn wait_authenticated(&self, timeout_ms: u64) -> Result<()> {
        self.navigate(&format!("https://tl.rulate.ru/book/{}", self.book), 25_000)?;
        let account = self.poll(timeout_ms, || {
            self.origin()?;
            self.observed_account()
        })?;
        match account {
            Some(id) if id == self.site_user => Ok(()),
            Some(_) => Err("signed into a different Rulate account".into()),
            None => Err("Rulate login identity not confirmed".into()),
        }
    }

    fn wait_chapter(&self, book: i64, timeout: u64) -> Result<Value> {
        if book != self.book {
            return Err("remote chapter scope mismatch".into());
        }
        self.poll(timeout, || {
            let url = self.page.url()?;
            Ok(chapter_id(&url, book).map(|_| url))
        })?
        .map(Value::String)
        .ok_or("remote chapter receipt timeout".into())
    }
}

impl RulatePage for RulateBrowser<'_> {
    fn perform(&mut self, command: Command<'_>) -> Result<Value> {
        self.check()?;
        match command {
            Command::Navigate {
                url, timeout_ms, ..
            } => return self.navigate(url, timeout_ms),
            Command::CurrentUrl => return Ok(json!(self.page.url()?)),
            Command::WaitChapter { book, timeout_ms } => {
                return self.wait_chapter(book, timeout_ms)
            }
            _ => {}
        }
        self.origin()?;
        self.on_page(command)
    }
}

impl RulateBrowser<'_> {
    fn on_page(&self, command: Command<'_>) -> Result<Value> {
        match command {
            Command::AccountId => self.account_id(),
            Command::Visible { selectors } => Ok(json!(self.find(selectors, true)?.is_some())),
            Command::Fill { selector, value } => self.fill(selector, value),
            Command::Select { selector, value } => self.select(selector, value),
            Command::Checked {
                selector,
                checked,
                required,
            } => self.checked(selector, checked, required),
            Command::Click {
                selectors,
                javascript,
                timeout_ms,
            } => self.click_control(selectors, javascript, timeout_ms),
            Command::Wait {
                selector,
                state,
                timeout_ms,
            } => self.wait_control(selector, state, timeout_ms),
            Command::Evaluate {
                script,
                argument,
                frame,
            } => self.evaluate(script, argument, frame),
            Command::WaitFor {
                script,
                argument,
                timeout_ms,
            } => self.wait_script(script, argument, timeout_ms),
            _ => Err("unsupported on-page command".into()),
        }
    }
}

fn valid_book_suffix(suffix: &str) -> bool {
    if suffix == "/edit/info" {
        return true;
    }
    let Some(rest) = suffix.strip_prefix('/') else {
        return false;
    };
    let (chapter, edit) = rest
        .strip_suffix("/edit")
        .map_or((rest, false), |s| (s, true));
    !chapter.is_empty()
        && chapter.bytes().all(|b| b.is_ascii_digit())
        && chapter
            .parse::<i64>()
            .is_ok_and(|id| id > 0 || (id == 0 && edit))
}

#[cfg(test)]
mod tests {
    use super::valid_book_suffix;
    #[test]
    fn only_exact_chapter_or_edit_paths() {
        for s in ["/0/edit", "/45", "/45/edit", "/edit/info"] {
            assert!(valid_book_suffix(s), "{s}");
        }
        for s in [
            "/0",
            "/../45",
            "/45/../edit",
            "/45?next=/",
            "/other",
            "/edit/info/other",
            "//evil.test",
            "/9223372036854775808",
        ] {
            assert!(!valid_book_suffix(s), "{s}");
        }
    }
}
