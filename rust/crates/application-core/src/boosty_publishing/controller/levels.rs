//! Complete, creator-verified observation before replacing subscription cache.
use super::native::profile;
use crate::boosty_publishing::{
    native::{BoostyDomEvidence, BoostyForm},
    page::{Access, Control},
    profile::BoostyBrowserConfig,
};
use fuul_storage_core::{project_store::ProjectStore, Result};
use serde_json::Value;

/// Observe a complete nonempty subscription list under the actual creator.
/// Unknown or interrupted observation never deactivates cached levels.
pub fn sync_boosty_levels(
    store: &mut ProjectStore,
    account: i64,
    control: &dyn Control,
    config: BoostyBrowserConfig,
    evidence: BoostyDomEvidence<'_>,
) -> Result<Vec<Value>> {
    if control.stopped() {
        return Err("Boosty level synchronization stopped".into());
    }
    evidence.validate()?;
    let profile = profile(store, account)?;
    let mut session = profile.launch(config)?;
    let observed = {
        let form = BoostyForm::open(session.page()?, profile.creator())?;
        form.observe_identity(profile.creator(), evidence.owner_link)?;
        if control.stopped() {
            return Err("Boosty level synchronization stopped".into());
        }
        // Do not change access or overwrite a preexisting draft to discover
        // levels. A form without an active subscription widget is an error.
        if form.read_access()? != Access::Subscribers {
            return Err("subscription widget not available in current form".into());
        }
        let rows = form.discover_levels()?;
        form.observe_identity(profile.creator(), evidence.owner_link)?;
        rows
    };
    session.close()?;
    if control.stopped() {
        return Err("Boosty level synchronization stopped".into());
    }
    let levels = store.replace_boosty_levels(account, &observed)?;
    store.boosty_auth_status(account, "authorized")?;
    Ok(levels)
}
