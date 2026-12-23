//! Resolve the same browser root and account names as the Python application.
//! Reuse directories in place, never copy cookies or reset a legacy profile.
use super::super::paths::{directory, ordinary};
use fuul_application_core::browser_runtime::shared_profile;
use fuul_storage_core::{workspace_profile, Result};
use serde_json::Value;
use std::{
    env, fs,
    io::ErrorKind,
    path::{Path, PathBuf},
};

fn optional_directory(path: &Path) -> Result<Option<PathBuf>> {
    match fs::symlink_metadata(path) {
        Ok(_) => Ok(Some(directory(path)?)),
        Err(error) if error.kind() == ErrorKind::NotFound => Ok(None),
        Err(error) => Err(error.into()),
    }
}

fn python_root(root: &Path) -> Result<Option<PathBuf>> {
    let home = env::home_dir();
    let path = match env::var("MY_PROJECT_PROFILES_ROOT") {
        Ok(raw) if !raw.trim().is_empty() => {
            let path = PathBuf::from(raw.trim());
            if let Ok(tail) = path.strip_prefix("~") {
                home.ok_or("cannot expand legacy browser profile root")?
                    .join(tail)
            } else if path.is_absolute() {
                path
            } else {
                // Python changes its cwd to the legacy runtime root.
                root.parent().ok_or("missing runtime root")?.join(path)
            }
        }
        Ok(_) | Err(env::VarError::NotPresent) => {
            let Some(home) = home else {
                return Ok(None);
            };
            home.join(".my_project").join("profiles")
        }
        Err(error) => return Err(error.into()),
    };
    optional_directory(&path)
}

fn check_marker(path: &Path, account: i64) -> Result<()> {
    let marker = path.join(".my_project_profile.json");
    let meta = ordinary(&marker).map_err(|_| {
        format!(
            "Existing browser profile has no valid account marker: {}",
            path.display()
        )
    })?;
    if !meta.is_file() || meta.len() == 0 || meta.len() > 16384 {
        return Err("invalid legacy browser account marker".into());
    }
    let value: Value = serde_json::from_slice(&fs::read(marker)?)?;
    if value["schema"] != 1 || value["account_id"] != account {
        return Err("browser profile belongs to a different account".into());
    }
    Ok(())
}

fn existing(root: &Path, account: i64, login: &str) -> Result<Option<String>> {
    // Older callers used the unsuffixed acc_ID name. Only these two exact
    // names are recognized; never select a renamed or ambiguous sibling.
    for name in [login, ""] {
        let expected = shared_profile(root, account, name)?;
        if let Some(path) = optional_directory(&expected)? {
            if path != expected {
                return Err("redirected browser account directory".into());
            }
            check_marker(&path, account)?;
            return Ok(Some(name.to_owned()));
        }
    }
    Ok(None)
}

fn choose(
    legacy: Option<PathBuf>,
    native: &Path,
    account: i64,
    login: &str,
    create: bool,
) -> Result<(PathBuf, String)> {
    if let Some(root) = &legacy {
        if let Some(name) = existing(root, account, login)? {
            return Ok((root.clone(), name));
        }
    }
    if let Some(root) = optional_directory(native)? {
        if let Some(name) = existing(&root, account, login)? {
            return Ok((root, name));
        }
    }
    if !create {
        return Err("No saved Rulate browser profile for this account; open login once".into());
    }
    Ok((
        legacy.unwrap_or_else(|| native.to_owned()),
        login.to_owned(),
    ))
}

pub(super) fn select(
    root: &Path,
    native: &Path,
    account: i64,
    login: &str,
    create: bool,
) -> Result<(PathBuf, String)> {
    if !workspace_profile::is_live(root)? {
        // Recorded and disposable CI must never access the user's profiles.
        return Ok((native.to_owned(), login.to_owned()));
    }
    choose(python_root(root)?, native, account, login, create)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    struct Fixture(PathBuf);
    impl Fixture {
        fn new() -> Self {
            use std::sync::atomic::{AtomicU64, Ordering};
            static NEXT_FIXTURE: AtomicU64 = AtomicU64::new(0);
            let path = env::temp_dir().join(format!(
                "fuul-legacy-browser-{}-{}-{}",
                std::process::id(),
                NEXT_FIXTURE.fetch_add(1, Ordering::Relaxed),
                std::time::SystemTime::now()
                    .duration_since(std::time::UNIX_EPOCH)
                    .unwrap()
                    .as_nanos()
            ));
            fs::create_dir(&path).unwrap();
            Self(path.canonicalize().unwrap())
        }
        fn account(&self, root: &Path, id: i64, login: &str) -> PathBuf {
            let path = shared_profile(root, id, login).unwrap();
            fs::create_dir_all(&path).unwrap();
            fs::write(
                path.join(".my_project_profile.json"),
                json!({"schema":1,"account_id":id}).to_string(),
            )
            .unwrap();
            fs::write(path.join("existing-session"), b"keep").unwrap();
            path
        }
    }
    impl Drop for Fixture {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn exact_python_profile_precedes_native_copy_without_modification() {
        let f = Fixture::new();
        let legacy = f.0.join("old");
        let native = f.0.join("native");
        let original = f.account(&legacy, 42, "owner");
        f.account(&native, 42, "owner");
        let before = fs::read(original.join(".my_project_profile.json")).unwrap();
        let chosen = choose(Some(legacy.clone()), &native, 42, "owner", false).unwrap();
        assert_eq!(chosen, (legacy, "owner".into()));
        assert_eq!(
            fs::read(original.join("existing-session")).unwrap(),
            b"keep"
        );
        assert_eq!(
            fs::read(original.join(".my_project_profile.json")).unwrap(),
            before
        );
        assert!(!original.join(".lock").exists());
    }

    #[test]
    fn unsuffixed_profile_and_previously_created_native_profile_are_reused() {
        let f = Fixture::new();
        let legacy = f.0.join("old");
        let native = f.0.join("native");
        f.account(&legacy, 42, "");
        f.account(&native, 43, "other");
        assert_eq!(
            choose(Some(legacy.clone()), &native, 42, "owner", false).unwrap(),
            (legacy.clone(), String::new())
        );
        assert_eq!(
            choose(Some(legacy.clone()), &native, 43, "other", false).unwrap(),
            (native.clone(), "other".into())
        );
        assert!(choose(Some(legacy.clone()), &native, 44, "new", false).is_err());
        assert_eq!(
            choose(Some(legacy.clone()), &native, 44, "new", true).unwrap(),
            (legacy.clone(), "new".into())
        );
        assert!(!shared_profile(&legacy, 44, "new").unwrap().exists());
    }

    #[test]
    fn wrong_marker_fails_closed_even_when_another_native_profile_exists() {
        let f = Fixture::new();
        let legacy = f.0.join("old");
        let native = f.0.join("native");
        let profile = f.account(&legacy, 42, "owner");
        f.account(&native, 42, "owner");
        let wrong = json!({"schema":1,"account_id":99}).to_string();
        fs::write(profile.join(".my_project_profile.json"), &wrong).unwrap();
        assert!(choose(Some(legacy), &native, 42, "owner", true).is_err());
        assert_eq!(
            fs::read_to_string(profile.join(".my_project_profile.json")).unwrap(),
            wrong
        );
    }
}
