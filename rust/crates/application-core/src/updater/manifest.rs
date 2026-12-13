//! Strict signed FUUL release schema. The caller verifies raw bytes first.
use serde::{Deserialize, Serialize};
use std::collections::BTreeSet;

type Result<T> = std::result::Result<T, String>;

pub(super) const MAX_MANIFEST: u64 = 512 * 1024;
pub(super) const MAX_PACKAGE: u64 = 512 * 1024 * 1024;
pub(super) const MAX_INSTALLED: u64 = 1024 * 1024 * 1024;
pub(super) const MAX_FILES: usize = 4096;

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub struct Version([u32; 3]);

impl Version {
    pub fn parse(raw: &str) -> Result<Self> {
        let mut fields = raw.split('.');
        let mut values = [0; 3];
        for value in &mut values {
            let field = fields.next().ok_or("missing version component")?;
            if field.is_empty()
                || field.len() > 10
                || (field.len() > 1 && field.starts_with('0'))
                || !field.bytes().all(|byte| byte.is_ascii_digit())
            {
                return Err("noncanonical stable version".into());
            }
            *value = field.parse().map_err(|_| "version overflow")?;
        }
        if fields.next().is_some() {
            return Err("extra version component".into());
        }
        Ok(Self(values))
    }
}

impl std::fmt::Display for Version {
    fn fmt(&self, formatter: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        let [major, minor, patch] = self.0;
        write!(formatter, "{major}.{minor}.{patch}")
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "kebab-case")]
pub enum Platform {
    WindowsX64,
    LinuxX64,
}

impl Platform {
    pub const fn native() -> Option<Self> {
        if cfg!(all(target_os = "windows", target_arch = "x86_64")) {
            Some(Self::WindowsX64)
        } else if cfg!(all(target_os = "linux", target_arch = "x86_64")) {
            Some(Self::LinuxX64)
        } else {
            None
        }
    }

    pub(super) const fn slug(self) -> &'static str {
        match self {
            Self::WindowsX64 => "windows-x64",
            Self::LinuxX64 => "linux-x64",
        }
    }

    pub(super) const fn executable(self) -> &'static str {
        match self {
            Self::WindowsX64 => "fuul.exe",
            Self::LinuxX64 => "fuul",
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct FileSpec {
    pub path: String,
    pub size: u64,
    pub sha256: String,
    pub executable: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Artifact {
    pub filename: String,
    pub size: u64,
    pub sha256: String,
    pub files: Vec<FileSpec>,
}

#[derive(Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Artifacts {
    #[serde(rename = "windows-x64")]
    pub windows: Option<Artifact>,
    #[serde(rename = "linux-x64")]
    pub linux: Option<Artifact>,
}

#[derive(Debug, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Manifest {
    pub schema: u8,
    pub product: String,
    pub channel: String,
    pub version: String,
    pub source_commit: String,
    pub cargo_lock_sha256: String,
    pub artifacts: Artifacts,
}

pub(super) fn hex(value: &str, len: usize) -> bool {
    value.len() == len
        && value
            .bytes()
            .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
}

fn safe_segment(segment: &str) -> bool {
    if segment.is_empty()
        || segment.len() > 120
        || segment == "."
        || segment == ".."
        || segment.ends_with('.')
        || !segment
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || b"._-".contains(&byte))
    {
        return false;
    }
    let stem = segment.split('.').next().unwrap_or("").to_ascii_uppercase();
    !matches!(stem.as_str(), "CON" | "PRN" | "AUX" | "NUL")
        && !((stem.starts_with("COM") || stem.starts_with("LPT"))
            && stem.len() == 4
            && stem.as_bytes()[3].is_ascii_digit())
}

pub(super) fn safe_path(path: &str) -> bool {
    !path.is_empty() && path.len() <= 240 && path.split('/').all(safe_segment)
}

fn validate_files(artifact: &Artifact, platform: Platform) -> Result<()> {
    if artifact.files.is_empty() || artifact.files.len() > MAX_FILES {
        return Err("signed file count outside limits".into());
    }
    let mut names = BTreeSet::new();
    let mut total = 0u64;
    let mut executable = false;
    for file in &artifact.files {
        if !safe_path(&file.path)
            || !hex(&file.sha256, 64)
            || !names.insert(file.path.to_ascii_lowercase())
        {
            return Err("invalid or duplicate signed file path/hash".into());
        }
        total = total
            .checked_add(file.size)
            .ok_or("installed size overflow")?;
        if total > MAX_INSTALLED {
            return Err("signed installed tree exceeds limit".into());
        }
        if file.path == platform.executable() {
            executable = file.executable && file.size > 0;
        }
    }
    // A file cannot also be a directory prefix (case-insensitive on Windows).
    for name in &names {
        for (index, _) in name.match_indices('/') {
            if names.contains(&name[..index]) {
                return Err("signed file/directory collision".into());
            }
        }
    }
    if !executable {
        return Err("missing signed FUUL entrypoint".into());
    }
    Ok(())
}

fn validate_artifact(artifact: &Artifact, version: Version, platform: Platform) -> Result<()> {
    let filename = format!("FUUL-{version}-{}.zip", platform.slug());
    if artifact.filename != filename
        || artifact.size == 0
        || artifact.size > MAX_PACKAGE
        || !hex(&artifact.sha256, 64)
    {
        return Err("invalid signed artifact identity".into());
    }
    validate_files(artifact, platform)
}

impl Manifest {
    pub(super) fn select(
        self,
        current: Version,
        floor: Version,
        platform: Platform,
    ) -> Result<Option<(Version, Artifact)>> {
        if self.schema != 1
            || self.product != "FUUL"
            || self.channel != "stable"
            || !hex(&self.source_commit, 40)
            || !hex(&self.cargo_lock_sha256, 64)
        {
            return Err("invalid signed FUUL release identity".into());
        }
        let version = Version::parse(&self.version)?;
        for (platform, artifact) in [
            (Platform::WindowsX64, &self.artifacts.windows),
            (Platform::LinuxX64, &self.artifacts.linux),
        ] {
            if let Some(artifact) = artifact {
                validate_artifact(artifact, version, platform)?;
            }
        }
        let selected = match platform {
            Platform::WindowsX64 => self.artifacts.windows,
            Platform::LinuxX64 => self.artifacts.linux,
        }
        .ok_or("release has no artifact for this platform")?;
        if version < current.max(floor) {
            return Err("signed release below installed version or version floor".into());
        }
        if version == current.max(floor) {
            return Ok(None);
        }
        Ok(Some((version, selected)))
    }
}
