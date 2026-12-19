//! Resolve exactly the reviewed saved key and packaged model.
use super::capture::Prepared;
use fuul_application_core::Session;
use fuul_provider_core::{catalog::Catalog, network::Config};
use fuul_storage_core::Result;
use serde_json::json;
use std::path::Path;

pub(super) fn session(root: &Path, plan: &Prepared) -> Result<Session> {
    let (key, settings, ledger) = plan.credentials(root)?;
    let catalog = Catalog::packaged()?;
    Ok(Session::open_from_settings(
        catalog.providers()["gemini"].clone(),
        &json!({"enabled":false}),
        &[key],
        &settings,
        &ledger,
        &plan.selection.model_id,
        Config::new(1, 0.35),
    )?)
}
