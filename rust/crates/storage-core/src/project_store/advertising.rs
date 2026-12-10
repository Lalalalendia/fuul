//! Account-owned internal advertising plans and exact mapping settlements.
mod pool;
mod plan;
mod settings;
mod settlement;

pub use plan::{AdPlan, AdTask};
pub use settings::AdSettingsPatch;

#[cfg(test)]
mod tests;
