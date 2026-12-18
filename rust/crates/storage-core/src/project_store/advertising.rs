//! Account-owned internal advertising plans and exact mapping settlements.
mod bulk;
mod maintenance;
mod plan;
mod pool;
mod publication;
mod settings;
mod settings_review;
mod settlement;

pub use bulk::{preview_bulk_ads, BulkAdRequest};
pub use maintenance::{preview_ad_maintenance, AdMaintenanceRequest};
pub use plan::{AdPlan, AdTask};
pub use publication::{AdApproval, AdOptions};
pub use settings::AdSettingsPatch;
pub use settings_review::preview_ad_settings;

#[cfg(test)]
mod tests;
