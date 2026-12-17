//! Owned ChromeDriver process and persistent Chrome profile.
mod process;

use super::{profile::Profile, webdriver::WebDriver};
use serde_json::json;
use std::{
    path::{Path, PathBuf},
    time::Duration,
};

type Result<T> = std::result::Result<T, String>;

pub struct BrowserConfig {
    pub driver: PathBuf,
    pub chrome: Option<PathBuf>,
    pub profiles_root: PathBuf,
    pub account: i64,
    pub login: String,
    pub headless: bool,
}

pub struct BrowserSession {
    page: Option<WebDriver>,
    process: process::DriverProcess,
    profile: Profile,
}

impl BrowserSession {
    pub fn launch(config: BrowserConfig) -> Result<Self> {
        Self::launch_inner(config, None)
    }

    /// A routine account-scoped job must never create a new browser profile.
    /// Its selected, existing account directory must already be marked.
    pub fn launch_saved(config: BrowserConfig) -> Result<Self> {
        let path = super::profile::shared_profile(
            &config.profiles_root,
            config.account,
            &config.login,
        )?;
        if !path.join(".my_project_profile.json").is_file() {
            return Err("saved browser profile is not initialized".into());
        }
        Self::launch_existing(config, &path)
    }

    pub(crate) fn launch_existing(config: BrowserConfig, path: &Path) -> Result<Self> {
        Self::launch_inner(config, Some(path))
    }

    fn launch_inner(config: BrowserConfig, existing: Option<&Path>) -> Result<Self> {
        if tokio::runtime::Handle::try_current().is_ok() {
            return Err("launch browser on a dedicated synchronous worker".into());
        }
        let driver = config
            .driver
            .canonicalize()
            .map_err(|_| "ChromeDriver executable unavailable")?;
        if !driver.is_file() {
            return Err("invalid ChromeDriver executable".into());
        }
        let chrome = config
            .chrome
            .as_ref()
            .map(|p| p.canonicalize())
            .transpose()
            .map_err(|_| "Chrome executable unavailable")?;
        if chrome.as_ref().is_some_and(|p| !p.is_file()) {
            return Err("invalid Chrome executable".into());
        }
        let mut profile = match existing {
            Some(path) => Profile::acquire_existing(path, config.account)?,
            None => Profile::acquire(&config.profiles_root, config.account, &config.login)?,
        };
        let capabilities = capabilities(&config, &profile, chrome.as_ref())?;
        let mut process = process::DriverProcess::start(&driver)?;
        let page = match process
            .ready(Duration::from_secs(20))
            .and_then(|port| WebDriver::connect(port, capabilities))
        {
            Ok(page) => page,
            Err(error) => {
                // Chrome may have launched even when session creation timed out.
                // Keep the lock for explicit reconciliation; do not kill unrelated Chrome.
                profile.retain_lock();
                return Err(error);
            }
        };
        Ok(Self {
            page: Some(page),
            process,
            profile,
        })
    }

    pub fn page(&mut self) -> Result<&mut WebDriver> {
        self.page
            .as_mut()
            .ok_or("browser session already closed".into())
    }

    pub fn close(mut self) -> Result<()> {
        self.shutdown()
    }

    fn shutdown(&mut self) -> Result<()> {
        let Some(page) = self.page.take() else {
            return Ok(());
        };
        let quit = page.quit();
        let process = self.process.stop();
        if quit.is_err() || process.is_err() {
            self.profile.retain_lock();
            return Err("browser cleanup not confirmed; profile lock retained".into());
        }
        Ok(())
    }
}

impl Drop for BrowserSession {
    fn drop(&mut self) {
        let _ = self.shutdown();
    }
}

fn capabilities(
    config: &BrowserConfig,
    profile: &Profile,
    chrome: Option<&PathBuf>,
) -> Result<serde_json::Value> {
    let path = profile
        .path
        .to_str()
        .ok_or("non-Unicode browser profile path")?;
    let mut args = vec![
        format!("--user-data-dir={path}"),
        "--no-first-run".into(),
        "--no-default-browser-check".into(),
        "--window-size=1200,850".into(),
    ];
    if config.headless {
        args.push("--headless=new".into());
    }
    let mut options = json!({"args":args,"detach":false});
    if let Some(chrome) = chrome {
        options["binary"] = json!(chrome
            .to_str()
            .ok_or("non-Unicode Chrome executable path")?);
    }
    Ok(
        json!({"browserName":"chrome","pageLoadStrategy":"eager","acceptInsecureCerts":false,
        "goog:chromeOptions":options,"timeouts":{"implicit":0,"pageLoad":25_000,"script":25_000}}),
    )
}
