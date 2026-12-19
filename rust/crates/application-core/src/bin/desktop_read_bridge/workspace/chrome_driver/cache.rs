//! Versioned, digest-checked local driver cache. Never overwrite an existing
//! executable or trust a path supplied by downloaded metadata.
use crate::workspace::paths::{directory, ordinary, private_directory};
use fuul_storage_core::Result;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    fs::{self, File, OpenOptions},
    io::{ErrorKind, Read, Write},
    path::{Path, PathBuf},
};

pub(super) const MAX_BINARY: u64 = 128 * 1024 * 1024;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub(super) struct Version(pub(super) [u32; 4]);

impl Version {
    pub(super) fn parse(raw: &str) -> Result<Self> {
        let mut fields = raw.trim().split('.');
        let mut values = [0; 4];
        for value in &mut values {
            let field = fields.next().ok_or("missing Chrome version field")?;
            if field.is_empty()
                || field.len() > 9
                || (field.len() > 1 && field.starts_with('0'))
                || !field.bytes().all(|b| b.is_ascii_digit())
            {
                return Err("invalid Chrome version".into());
            }
            *value = field.parse()?;
        }
        if fields.next().is_some() || values[0] < 115 {
            return Err("Chrome 115 or newer required for automatic driver setup".into());
        }
        Ok(Self(values))
    }

    pub(super) fn build(self) -> String {
        let [major, minor, build, _] = self.0;
        format!("{major}.{minor}.{build}")
    }
}

impl std::fmt::Display for Version {
    fn fmt(&self, out: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        let [major, minor, build, patch] = self.0;
        write!(out, "{major}.{minor}.{build}.{patch}")
    }
}

pub(super) fn binary_name(platform: &str) -> &'static str {
    if platform == "win64" {
        "chromedriver.exe"
    } else {
        "chromedriver"
    }
}

pub(super) struct Cache {
    parent: PathBuf,
    target: PathBuf,
    chrome: Version,
    platform: &'static str,
}

fn private_dir(path: &Path) -> Result<PathBuf> {
    match fs::symlink_metadata(path) {
        Ok(_) => {}
        Err(error) if error.kind() == ErrorKind::NotFound => private_directory(path)?,
        Err(error) => return Err(error.into()),
    }
    let canonical = directory(path)?;
    if canonical != path {
        return Err("redirected browser tools directory".into());
    }
    Ok(canonical)
}

fn digest(path: &Path) -> Result<String> {
    let meta = ordinary(path)?;
    if !meta.is_file() || meta.len() == 0 || meta.len() > MAX_BINARY {
        return Err("invalid cached ChromeDriver size".into());
    }
    let mut file = File::open(path)?;
    let mut hash = Sha256::new();
    let mut block = [0; 65536];
    loop {
        let count = file.read(&mut block)?;
        if count == 0 {
            break;
        }
        hash.update(&block[..count]);
    }
    Ok(format!("{:x}", hash.finalize()))
}

impl Cache {
    pub(super) fn open(root: &Path, chrome: Version, platform: &'static str) -> Result<Self> {
        let parent = private_dir(&root.join(".fuul-browser-tools"))?;
        let target = parent.join(format!("chrome-{}-{platform}", chrome.build()));
        Ok(Self {
            parent,
            target,
            chrome,
            platform,
        })
    }

    pub(super) fn existing(&self) -> Result<Option<PathBuf>> {
        match fs::symlink_metadata(&self.target) {
            Err(error) if error.kind() == ErrorKind::NotFound => return Ok(None),
            Err(error) => return Err(error.into()),
            Ok(_) => {}
        }
        if directory(&self.target)? != self.target {
            return Err("redirected ChromeDriver cache".into());
        }
        let record = self.target.join("receipt.json");
        let meta = ordinary(&record)?;
        if !meta.is_file() || meta.len() > 4096 {
            return Err("invalid ChromeDriver cache receipt".into());
        }
        let value: Value = serde_json::from_slice(&fs::read(record)?)?;
        let driver = Version::parse(value["version"].as_str().ok_or("missing driver version")?)?;
        let path = self.target.join(binary_name(self.platform));
        if value["schema"] != 1
            || value["platform"] != self.platform
            || driver.0[..3] != self.chrome.0[..3]
            || value["sha256"].as_str() != Some(digest(&path)?.as_str())
        {
            return Err("cached ChromeDriver changed; use a trusted manual driver".into());
        }
        Ok(Some(path))
    }

    pub(super) fn install(&self, driver: Version, bytes: &[u8]) -> Result<PathBuf> {
        if driver.0[..3] != self.chrome.0[..3]
            || bytes.is_empty()
            || bytes.len() as u64 > MAX_BINARY
        {
            return Err("ChromeDriver cache input invalid".into());
        }
        let nonce = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)?
            .as_nanos();
        let stage = self
            .parent
            .join(format!(".driver-stage-{}-{nonce}", std::process::id()));
        private_directory(&stage)?;
        let result = self.write_stage(&stage, driver, bytes);
        if result.is_err() {
            let _ = fs::remove_dir_all(&stage);
        }
        result
    }

    fn write_stage(&self, stage: &Path, driver: Version, bytes: &[u8]) -> Result<PathBuf> {
        let binary = stage.join(binary_name(self.platform));
        let mut file = OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(&binary)?;
        file.write_all(bytes)?;
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            file.set_permissions(fs::Permissions::from_mode(0o700))?;
        }
        file.sync_all()?;
        drop(file);
        let receipt = json!({
            "schema":1,"version":driver.to_string(),"platform":self.platform,
            "sha256":digest(&binary)?
        });
        let mut file = OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(stage.join("receipt.json"))?;
        file.write_all(&serde_json::to_vec(&receipt)?)?;
        file.sync_all()?;
        drop(file);
        if self.existing()?.is_some() {
            fs::remove_dir_all(stage)?;
        } else {
            // Existing nonempty directories cannot be replaced by rename.
            fs::rename(stage, &self.target)?;
        }
        self.existing()?
            .ok_or_else(|| "driver cache installation absent".into())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cache_reuses_exact_build_and_rejects_modified_binary() {
        let root = std::env::temp_dir().join(format!(
            "fuul-driver-cache-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        fs::create_dir(&root).unwrap();
        let root = root.canonicalize().unwrap();
        let version = Version::parse("145.0.7650.15").unwrap();
        let cache = Cache::open(&root, version, "win64").unwrap();
        assert!(cache.existing().unwrap().is_none());
        let path = cache.install(version, b"fixture executable").unwrap();
        assert_eq!(cache.existing().unwrap(), Some(path.clone()));
        let other = Cache::open(&root, Version::parse("146.0.7700.1").unwrap(), "win64").unwrap();
        assert!(other.existing().unwrap().is_none());
        fs::write(&path, b"changed").unwrap();
        assert!(cache.existing().is_err());
        assert_eq!(fs::read(&path).unwrap(), b"changed");
        fs::remove_dir_all(root).unwrap();
    }
}
