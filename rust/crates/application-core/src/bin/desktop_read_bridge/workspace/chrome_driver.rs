//! Provision a matching ChromeDriver from Google's fixed CfT HTTPS endpoints.
//! Only the expected executable is extracted; no archive path is trusted.
#[path = "chrome_driver/cache.rs"]
mod cache;

use super::paths::directory;
use fuul_storage_core::{workspace_profile, Result};
use reqwest::{redirect::Policy, Client};
use std::{ffi::OsStr, io::Read, path::Path, time::Duration};

const MAX_ZIP: usize = 32 * 1024 * 1024;
const MAX_BINARY: u64 = 128 * 1024 * 1024;

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
struct Version([u32; 4]);

impl Version {
    fn parse(raw: &str) -> Result<Self> {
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

    fn build(self) -> String {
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

fn platform() -> Result<&'static str> {
    if cfg!(all(target_os = "windows", target_arch = "x86_64")) {
        Ok("win64")
    } else if cfg!(all(target_os = "linux", target_arch = "x86_64")) {
        Ok("linux64")
    } else {
        Err("automatic ChromeDriver not supported on this platform".into())
    }
}

fn binary_name(platform: &str) -> &'static str {
    if platform == "win64" {
        "chromedriver.exe"
    } else {
        "chromedriver"
    }
}

fn urls(chrome: Version, driver: Version, platform: &str) -> (String, String) {
    (
        format!(
            "https://googlechromelabs.github.io/chrome-for-testing/LATEST_RELEASE_{}",
            chrome.build()
        ),
        format!(
            "https://storage.googleapis.com/chrome-for-testing-public/{driver}/{platform}/chromedriver-{platform}.zip"
        ),
    )
}

async fn get(client: &Client, url: &str, max: usize) -> Result<Vec<u8>> {
    let mut response = client.get(url).send().await?.error_for_status()?;
    if response
        .content_length()
        .is_some_and(|len| len > max as u64)
    {
        return Err("ChromeDriver response exceeds limit".into());
    }
    let mut bytes = Vec::new();
    while let Some(chunk) = response.chunk().await? {
        if chunk.len() > max.saturating_sub(bytes.len()) {
            return Err("ChromeDriver response exceeds limit".into());
        }
        bytes.extend_from_slice(&chunk);
    }
    Ok(bytes)
}

fn extract(bytes: &[u8], platform: &str) -> Result<Vec<u8>> {
    let mut archive = zip::ZipArchive::new(std::io::Cursor::new(bytes))?;
    let expected = format!("chromedriver-{platform}/{}", binary_name(platform));
    let mut output = None;
    for i in 0..archive.len() {
        let mut entry = archive.by_index(i)?;
        if entry.name() != expected {
            continue;
        }
        if output.is_some()
            || !entry.is_file()
            || entry.size() == 0
            || entry.size() > MAX_BINARY
            || entry
                .unix_mode()
                .is_some_and(|mode| mode & 0o170000 != 0 && mode & 0o170000 != 0o100000)
        {
            return Err("unexpected ChromeDriver ZIP entry".into());
        }
        let size = entry.size();
        let mut data = Vec::new();
        (&mut entry).take(MAX_BINARY + 1).read_to_end(&mut data)?;
        if data.len() as u64 != size {
            return Err("incomplete ChromeDriver ZIP entry".into());
        }
        output = Some(data);
    }
    output.ok_or_else(|| "ChromeDriver executable absent from official archive".into())
}

async fn download(chrome: Version, platform: &str) -> Result<(Version, Vec<u8>)> {
    let client = Client::builder()
        .https_only(true)
        .redirect(Policy::none())
        .connect_timeout(Duration::from_secs(10))
        .timeout(Duration::from_secs(70))
        .build()?;
    let (version_url, _) = urls(chrome, chrome, platform);
    let response = get(&client, &version_url, 128).await?;
    let driver = Version::parse(std::str::from_utf8(&response)?)?;
    if driver.0[..3] != chrome.0[..3] {
        return Err("Google did not return a matching Chrome build".into());
    }
    let (_, archive_url) = urls(chrome, driver, platform);
    let bytes = get(&client, &archive_url, MAX_ZIP).await?;
    Ok((driver, extract(&bytes, platform)?))
}

pub(super) fn run(root: &Path, chrome_version: &OsStr) -> Result<()> {
    let root = directory(root)?;
    if !workspace_profile::is_live(&root)? {
        return Err("automatic driver setup requires an admitted live profile".into());
    }
    let chrome = Version::parse(chrome_version.to_str().ok_or("invalid Chrome version")?)?;
    let platform = platform()?;
    let cache = cache::Cache::open(&root, chrome, platform)?;
    let path = if let Some(path) = cache.existing()? {
        path
    } else {
        let runtime = tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()?;
        let (driver, bytes) = runtime.block_on(download(chrome, platform))?;
        cache.install(driver, &bytes)?
    };
    println!("{}", serde_json::json!({"driver":path}));
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{Cursor, Write};
    use zip::write::SimpleFileOptions;

    #[test]
    fn only_fixed_google_urls_and_canonical_builds() {
        let chrome = Version::parse("145.0.7650.15").unwrap();
        let driver = Version::parse("145.0.7650.29").unwrap();
        let (lookup, archive) = urls(chrome, driver, "win64");
        assert!(lookup.ends_with("/LATEST_RELEASE_145.0.7650"));
        assert_eq!(
            archive,
            "https://storage.googleapis.com/chrome-for-testing-public/145.0.7650.29/win64/chromedriver-win64.zip"
        );
        for value in ["145.0.1", "114.0.1.1", "145.0.1.1/../", "145.00.1.1"] {
            assert!(Version::parse(value).is_err());
        }
    }

    fn fixture(entries: &[&str]) -> Vec<u8> {
        let mut zip = zip::ZipWriter::new(Cursor::new(Vec::new()));
        for name in entries {
            zip.start_file(*name, SimpleFileOptions::default()).unwrap();
            zip.write_all(b"fixture executable").unwrap();
        }
        zip.finish().unwrap().into_inner()
    }

    #[test]
    fn extract_only_expected_file_without_following_paths() {
        let bytes = fixture(&["../../other", "chromedriver-win64/chromedriver.exe"]);
        assert_eq!(extract(&bytes, "win64").unwrap(), b"fixture executable");
        assert!(extract(&fixture(&["chromedriver.exe"]), "win64").is_err());
        assert!(extract(&bytes, "linux64").is_err());
    }
}
