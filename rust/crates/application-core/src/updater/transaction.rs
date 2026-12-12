//! M10B: retained-tree transaction adapted from rar2/Akula's journal contract.
//! Only disposable, explicitly marked install roots are admitted in this stage.
use super::manifest::{Platform, Version};
use super::tree::{fingerprint, io, ordinary, sync_dir, verify_signed, Result};
use super::trust::VerifiedPackage;
use std::fs;
use std::path::Path;

mod journal;
mod layout;
mod ledger;
mod recovery;

use journal::Plan;
use layout::rename;
pub use layout::FixtureInstall;
pub use recovery::Recovery;

impl FixtureInstall {
    pub(super) fn record_initial(&self, version: Version) -> Result<()> {
        ledger::record_initial(&self.root, version)
    }

    pub(super) fn installed_version(&self) -> Result<Version> {
        ledger::installed_version(&self.root)
    }

    /// Record immutable journal evidence before renaming the active tree.
    pub fn prepare(&self, current: Version, package: &VerifiedPackage) -> Result<()> {
        let version = package.offer().version();
        if version <= current {
            return Err("fixture candidate not newer".into());
        }
        if package.offer().platform() != Platform::native().ok_or("unsupported platform")? {
            return Err("fixture candidate platform mismatch".into());
        }
        let current_hash = fingerprint(&self.current())?;
        let active = self.active();
        let history = self.root.join(format!(".fuul-history-{version}"));
        if ordinary(&active)?.is_some() || ordinary(&history)?.is_some() {
            return Err("unresolved or previously attempted fixture update".into());
        }
        fs::create_dir(&active).map_err(io)?;
        sync_dir(&self.root)?;
        let stage = super::archive::stage(package, &active)?;
        let candidate_hash = verify_signed(stage.directory(), &package.offer().artifact().files)?;
        journal::write(
            &active,
            &Plan {
                schema: 1,
                version: version.to_string(),
                previous_version: current.to_string(),
                previous_hash: current_hash,
                candidate_hash,
            },
        )
    }

    /// Retain the running tree only after the external launcher has quiesced
    /// it. This fixture API never shuts down an arbitrary running process.
    pub fn retain(&self) -> Result<()> {
        let plan = self.plan()?;
        if journal::terminal(&self.active(), &plan)?.is_some()
            || ordinary(&self.previous())?.is_some()
            || ordinary(&self.failed())?.is_some()
            || fingerprint(&self.current())? != plan.previous_hash
            || fingerprint(&self.staged(&plan))? != plan.candidate_hash
        {
            return Err("retention state or tree identity mismatch".into());
        }
        rename(&self.current(), &self.previous())
    }

    pub fn activate(&self) -> Result<()> {
        let plan = self.plan()?;
        if journal::terminal(&self.active(), &plan)?.is_some()
            || ordinary(&self.current())?.is_some()
            || ordinary(&self.failed())?.is_some()
            || fingerprint(&self.previous())? != plan.previous_hash
            || fingerprint(&self.staged(&plan))? != plan.candidate_hash
        {
            return Err("activation state or tree identity mismatch".into());
        }
        rename(&self.staged(&plan), &self.current())
    }

    /// Only the fixture supervisor may provide the bounded health check.
    /// The installed launcher needs a generation-bound first-frame ACK.
    pub fn finish_fixture(
        &self,
        health: impl FnOnce(&Path, &str) -> Result<()>,
    ) -> Result<Recovery> {
        let plan = self.plan()?;
        if journal::terminal(&self.active(), &plan)?.is_some()
            || ordinary(&self.staged(&plan))?.is_some()
            || ordinary(&self.failed())?.is_some()
            || fingerprint(&self.previous())? != plan.previous_hash
        {
            return Err("fixture is not in an activated state".into());
        }
        if self.verify_current(&plan).is_err() {
            return self.recover();
        }
        if health(&self.current(), &plan.version).is_err() || self.verify_current(&plan).is_err() {
            return self.recover();
        }
        journal::mark(&self.active(), &plan, journal::Terminal::Confirmed)?;
        self.recover()
    }

    /// A live, disabled GUI has acknowledged its signed generation. Unlike
    /// finish_fixture, every failure here is HOLD, never a live-tree rollback.
    pub(super) fn confirm_live(&self, version: Version) -> Result<()> {
        let plan = self.plan()?;
        if Version::parse(&plan.version)? != version
            || journal::terminal(&self.active(), &plan)?.is_some()
            || ordinary(&self.staged(&plan))?.is_some()
            || ordinary(&self.failed())?.is_some()
            || fingerprint(&self.previous())? != plan.previous_hash
        {
            return Err("HOLD: live confirmation layout mismatch".into());
        }
        self.verify_current(&plan)?;
        journal::mark(&self.active(), &plan, journal::Terminal::Confirmed)?;
        recovery::archive(self, &plan, journal::Terminal::Confirmed)?;
        Ok(())
    }

    pub fn recover(&self) -> Result<Recovery> {
        recovery::recover(self)
    }
}
