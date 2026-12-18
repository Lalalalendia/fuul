//! Open the original Python AI Studio profile in place, without erasing it.
use crate::browser_runtime::{initialize_new_profile, BrowserConfig, BrowserSession};
use ring::digest::{digest, SHA1_FOR_LEGACY_USE_ONLY};
use std::{
    fs,
    path::{Path, PathBuf},
};

type Result<T> = std::result::Result<T, String>;

fn ordinary_dir(path: &Path) -> Result<PathBuf> {
    let meta = fs::symlink_metadata(path).map_err(|_| "AI Studio directory missing")?;
    let canonical = path
        .canonicalize()
        .map_err(|_| "AI Studio directory unavailable")?;
    if !meta.is_dir() || meta.file_type().is_symlink() || canonical != path {
        return Err("redirected AI Studio directory".into());
    }
    Ok(canonical)
}

fn ensure_dir(path: &Path) -> Result<PathBuf> {
    match fs::symlink_metadata(path) {
        Ok(_) => ordinary_dir(path),
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
            fs::create_dir(path).map_err(|_| "cannot create AI Studio directory")?;
            ordinary_dir(path)
        }
        Err(_) => Err("AI Studio directory unavailable".into()),
    }
}

fn profile_name(name: &str) -> bool {
    !name.is_empty()
        && name.len() <= 100
        && !name.starts_with(['.', '_'])
        && !name.ends_with(['.', '_'])
        && name.chars().all(|c| {
            c.is_ascii_alphanumeric() || matches!(c, '_' | '-' | '.' | 'А'..='Я' | 'а'..='я')
        })
}

// Compatibility only: the Python worker uses the first 32 bits of SHA-1.
fn account(name: &str) -> i64 {
    let value = digest(&SHA1_FOR_LEGACY_USE_ONLY, name.as_bytes());
    let bytes = value.as_ref();
    let prefix = u32::from_be_bytes([bytes[0], bytes[1], bytes[2], bytes[3]]);
    i64::from(prefix % 2_000_000_000) + 1
}

pub fn launch(root: &Path, driver: &Path, name: &str) -> Result<BrowserSession> {
    if !profile_name(name) {
        return Err("invalid AI Studio profile name".into());
    }
    let root = root.canonicalize().map_err(|_| "workspace unavailable")?;
    let studio = ensure_dir(&root.join("ai_studio"))?;
    let profiles = ensure_dir(&studio.join("profiles"))?;
    let path = profiles.join(name);
    let account = account(name);
    match fs::symlink_metadata(&path) {
        Ok(_) => {
            ordinary_dir(&path)?;
        }
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
            initialize_new_profile(&path, account)?;
        }
        Err(_) => return Err("AI Studio profile unavailable".into()),
    }
    let driver = driver
        .canonicalize()
        .map_err(|_| "ChromeDriver unavailable")?;
    let config = BrowserConfig {
        driver,
        chrome: None,
        profiles_root: profiles,
        account,
        login: String::new(),
        headless: false,
    };
    BrowserSession::launch_existing(config, &path)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn legacy_identity_and_safe_names() {
        assert_eq!(account("Default"), 156_756_427);
        assert!(profile_name("Default"));
        assert!(profile_name("Google-2"));
        assert!(profile_name("Переводы"));
        for name in ["", ".", "..", "../Default", "a/b", "a\\b", "_", "x:"] {
            assert!(!profile_name(name));
        }
    }
}
