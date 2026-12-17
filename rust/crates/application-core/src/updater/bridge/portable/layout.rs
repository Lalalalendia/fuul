//! Private, versioned executable directories and independently reverified
//! signed manifests. Never change the current executable or the data root.
use super::super::super::archive::stage;
use super::super::super::manifest::{Platform, Version, MAX_MANIFEST};
use super::super::super::tree::{io, is_dir, ordinary, sync_dir, verify_signed, Result};
use super::super::super::trust::{admit, VerifiedOffer, VerifiedPackage};
use std::{
    fs::{self, File, OpenOptions},
    io::{Read, Write},
    path::{Path, PathBuf},
};

const STORE: &str = ".fuul-versions";
const MAX_GENERATIONS: usize = 512;

pub(crate) struct Candidate {
    pub(crate) app: PathBuf,
    version: Version,
}

pub(crate) struct Layout {
    store: PathBuf,
    platform: Platform,
    _lease: File,
}

pub(crate) fn anchor(executable: &Path) -> Result<PathBuf> {
    let exe = executable.canonicalize().map_err(io)?;
    let parent = exe.parent().ok_or("executable parent absent")?;
    let mut root = parent;
    if parent.file_name().and_then(|n| n.to_str()) == Some("app") {
        let version = parent.parent().ok_or("version parent absent")?;
        let store = version.parent().ok_or("version store parent absent")?;
        if store.file_name().and_then(|n| n.to_str()) == Some(STORE) {
            let name = version
                .file_name()
                .and_then(|n| n.to_str())
                .ok_or("invalid version directory")?;
            Version::parse(name.strip_prefix('v').ok_or("invalid version directory")?)?;
            root = store.parent().ok_or("install root absent")?;
        }
    }
    Ok(root.to_path_buf())
}

pub(super) fn check_root(root: &Path, platform: Platform) -> Result<()> {
    if !is_dir(root)? || root.canonicalize().map_err(io)? != root {
        return Err("ordinary portable installation root required".into());
    }
    if ordinary(&root.join("projects.sqlite3"))?.is_some() {
        return Err("application and user data directories must be separate".into());
    }
    if !ordinary(&root.join(platform.executable()))?.is_some_and(|meta| meta.is_file()) {
        return Err("original FUUL executable missing".into());
    }
    Ok(())
}

fn read(path: &Path, limit: u64) -> Result<Vec<u8>> {
    if !ordinary(path)?.is_some_and(|meta| meta.is_file() && meta.len() <= limit) {
        return Err("missing or oversized update proof".into());
    }
    let mut bytes = Vec::new();
    File::open(path)
        .map_err(io)?
        .take(limit + 1)
        .read_to_end(&mut bytes)
        .map_err(io)?;
    if bytes.is_empty() || bytes.len() as u64 > limit {
        return Err("update proof outside size limit".into());
    }
    Ok(bytes)
}

fn write(path: &Path, data: &[u8]) -> Result<()> {
    let mut file = OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(path)
        .map_err(io)?;
    file.write_all(data)
        .and_then(|_| file.sync_all())
        .map_err(io)
}

fn zero() -> Version {
    Version::parse("0.0.0").expect("fixed zero version")
}

fn offer(key: &[u8; 32], directory: &Path, platform: Platform) -> Result<VerifiedOffer> {
    let raw = read(&directory.join("latest.json"), MAX_MANIFEST)?;
    let signature = read(&directory.join("latest.json.sig"), 64)?;
    admit(key, &raw, &signature, zero(), zero(), platform)?
        .ok_or_else(|| "invalid staged release version".into())
}

fn confirmed_marker(version: Version) -> Vec<u8> {
    format!("FUUL verified portable generation {version}\n").into_bytes()
}

impl Layout {
    pub(crate) fn open(root: &Path, platform: Platform, create: bool) -> Result<Option<Self>> {
        check_root(root, platform)?;
        let store = root.join(STORE);
        if !is_dir(&store)? {
            if !create {
                return Ok(None);
            }
            fs::create_dir(&store).map_err(io)?;
        }
        if store.canonicalize().map_err(io)? != store {
            return Err("redirected version store".into());
        }
        let lock_path = store.join("lease");
        if ordinary(&lock_path)?.is_some_and(|meta| !meta.is_file() || meta.len() != 0) {
            return Err("invalid portable updater lock".into());
        }
        let lease = OpenOptions::new()
            .read(true)
            .write(true)
            .create(true)
            .truncate(false)
            .open(lock_path)
            .map_err(io)?;
        lease.try_lock().map_err(|error| error.to_string())?;
        Ok(Some(Self {
            store,
            platform,
            _lease: lease,
        }))
    }

    fn inventory(&self) -> Result<(Version, Option<Version>)> {
        let mut floor = zero();
        let mut newest = None;
        for (index, entry) in fs::read_dir(&self.store).map_err(io)?.enumerate() {
            if index >= MAX_GENERATIONS {
                return Err("too many portable update records".into());
            }
            let entry = entry.map_err(io)?;
            let name = entry
                .file_name()
                .into_string()
                .map_err(|_| "invalid version filename")?;
            if let Some(raw) = name.strip_prefix("floor-") {
                let version = Version::parse(raw)?;
                if read(&entry.path(), 128)? != confirmed_marker(version) {
                    return Err("invalid durable update floor".into());
                }
                floor = floor.max(version);
            } else if let Some(raw) = name.strip_prefix('v') {
                let version = Version::parse(raw)?;
                if !is_dir(&entry.path())? {
                    return Err("invalid staged version directory".into());
                }
                newest = Some(newest.map_or(version, |old: Version| old.max(version)));
            }
        }
        Ok((floor, newest))
    }

    fn verified(&self, key: &[u8; 32], version: Version) -> Result<Candidate> {
        let directory = self.store.join(format!("v{version}"));
        if !is_dir(&directory)? || directory.canonicalize().map_err(io)? != directory {
            return Err("staged generation missing or redirected".into());
        }
        let offer = offer(key, &directory, self.platform)?;
        if offer.version() != version {
            return Err("staged manifest and directory version differ".into());
        }
        let app = directory.join("app");
        verify_signed(&app, &offer.artifact().files)?;
        Ok(Candidate { app, version })
    }

    /// A failed unconfirmed generation cannot hide an older, already
    /// admitted signed generation. Missing/tampered confirmed files fail.
    pub(crate) fn confirmed_newer(
        &self,
        key: &[u8; 32],
        current: Version,
    ) -> Result<Option<Candidate>> {
        let floor = self.inventory()?.0;
        if floor > current {
            self.verified(key, floor).map(Some)
        } else {
            Ok(None)
        }
    }

    pub(crate) fn select(&self, key: &[u8; 32], current: Version) -> Result<Option<Candidate>> {
        let (floor, newest) = self.inventory()?;
        if newest.unwrap_or(current).max(current) < floor {
            return Err("confirmed portable generation missing; refusing downgrade".into());
        }
        match newest {
            Some(version) if version > current => self.verified(key, version).map(Some),
            _ => Ok(None),
        }
    }

    pub(crate) fn prepare(
        &self,
        key: &[u8; 32],
        package: &VerifiedPackage,
        current: Version,
    ) -> Result<()> {
        let version = package.offer().version();
        let (floor, newest) = self.inventory()?;
        if version <= current.max(floor) || newest.is_some_and(|old| old > version) {
            return Err("portable update is not newer than admitted version".into());
        }
        let (raw, signature) = package.offer().manifest_proof();
        let admitted = admit(key, raw, signature, current, floor, self.platform)?
            .ok_or("no newer signed portable release")?;
        if admitted.sha256() != package.offer().sha256() {
            return Err("portable package proof mismatch".into());
        }
        if newest == Some(version) {
            let directory = self.store.join(format!("v{version}"));
            if read(&directory.join("latest.json"), MAX_MANIFEST)? != raw {
                return Err("same-version release proof differs".into());
            }
            self.verified(key, version)?;
            return Ok(());
        }
        self.write_candidate(key, package, version)
    }

    fn write_candidate(
        &self,
        key: &[u8; 32],
        package: &VerifiedPackage,
        version: Version,
    ) -> Result<()> {
        let nonce = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map_err(|error| error.to_string())?
            .as_nanos();
        let pending = self
            .store
            .join(format!(".stage-{}-{nonce}", std::process::id()));
        fs::create_dir(&pending).map_err(io)?;
        let result = self.stage_private(&pending, package, version);
        if result.is_err() {
            // Only our unpublished unique directory is removed.
            let _ = fs::remove_dir_all(&pending);
        }
        result?;
        self.verified(key, version)?;
        Ok(())
    }

    fn stage_private(
        &self,
        pending: &Path,
        package: &VerifiedPackage,
        version: Version,
    ) -> Result<()> {
        let staged = stage(package, pending)?;
        fs::rename(staged.directory(), pending.join("app")).map_err(io)?;
        let (raw, signature) = package.offer().manifest_proof();
        write(&pending.join("latest.json"), raw)?;
        write(&pending.join("latest.json.sig"), signature)?;
        sync_dir(pending)?;
        let target = self.store.join(format!("v{version}"));
        if ordinary(&target)?.is_some() {
            return Err("portable release already exists".into());
        }
        fs::rename(pending, target).map_err(io)?;
        sync_dir(&self.store)
    }

    pub(crate) fn confirm(&self, candidate: &Candidate) -> Result<()> {
        let (floor, _) = self.inventory()?;
        if candidate.version < floor {
            return Err("cannot confirm a lower version".into());
        }
        if candidate.version > floor {
            write(
                &self.store.join(format!("floor-{}", candidate.version)),
                &confirmed_marker(candidate.version),
            )?;
            sync_dir(&self.store)?;
        }
        Ok(())
    }
}
