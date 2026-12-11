//! View-only filtering and stable ID selection; never touches SQLite.
mod sort;
use chrono::NaiveDate;
use serde_json::Value;
use std::collections::{BTreeMap, BTreeSet};

use sort::SortSpec;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct LifecycleFilters {
    pub active: bool,
    pub completed: bool,
    pub archive: bool,
}

impl Default for LifecycleFilters {
    fn default() -> Self {
        Self {
            active: true,
            completed: true,
            archive: true,
        }
    }
}

impl LifecycleFilters {
    fn includes(self, row: &Value) -> bool {
        let lifecycle = row["lifecycle_status"]
            .as_str()
            .filter(|s| !s.is_empty())
            .unwrap_or("active");
        match lifecycle.trim().to_ascii_lowercase().as_str() {
            "active" => self.active,
            "completed" => self.completed,
            "archive" => self.archive,
            _ => false,
        }
    }
}

fn id(row: &Value) -> i64 {
    row["id"].as_i64().unwrap_or(0)
}

fn translating(row: &Value) -> bool {
    let field = |key: &str| row[key].as_str().unwrap_or("").trim().to_ascii_lowercase();
    field("stage") == "translator"
        && matches!(
            field("status").as_str(),
            "translation_preparing"
                | "glossary_preparing"
                | "glossary_running"
                | "translation_running"
        )
}

/// A visible row is identified by its immutable project ID, never by its
/// old table position. Hidden or foreign rows cannot remain selected.
#[derive(Default)]
pub struct ProjectView {
    account: Option<i64>,
    filters: LifecycleFilters,
    sort: SortSpec,
    rows: Vec<Value>,
    visible: Vec<usize>,
    selected: BTreeSet<i64>,
    previous: BTreeMap<i64, BTreeSet<i64>>,
}

impl ProjectView {
    pub fn account(&self) -> Option<i64> {
        self.account
    }

    pub fn switch(&mut self, account: Option<i64>) {
        if let Some(old) = self.account {
            if !self.rows.is_empty() {
                self.previous.insert(old, self.selected.clone());
            }
        }
        self.account = account;
        self.rows.clear();
        self.visible.clear();
        self.selected.clear();
    }

    pub fn install(&mut self, account: i64, mut rows: Vec<Value>) -> Result<(), String> {
        if self.account != Some(account) {
            return Err("stale account result".into());
        }
        let mut ids = BTreeSet::new();
        if rows
            .iter()
            .any(|r| r["account_id"] != account || id(r) <= 0 || !ids.insert(id(r)))
        {
            return Err("invalid or foreign project list row".into());
        }
        self.sort.apply(&mut rows);
        self.rows = rows;
        self.selected = self.previous.get(&account).cloned().unwrap_or_default();
        self.rebuild();
        Ok(())
    }

    pub fn set_filters(&mut self, filters: LifecycleFilters) {
        self.filters = filters;
        self.rebuild();
    }

    /// -1 restores the original working order; 0–9 select visible columns.
    /// Sorting changes no IDs or SQLite data, and preserves even empty selection.
    pub fn set_sort(
        &mut self,
        column: i32,
        descending: bool,
        today: NaiveDate,
    ) -> Result<(), String> {
        self.sort = SortSpec::new(column, descending, today)?;
        self.sort.apply(&mut self.rows);
        self.rebuild_visible();
        Ok(())
    }

    pub fn filters(&self) -> LifecycleFilters {
        self.filters
    }

    pub fn rows(&self) -> impl Iterator<Item = &Value> {
        self.visible.iter().map(|&index| &self.rows[index])
    }

    pub fn selected_ids(&self) -> Vec<i64> {
        self.selected.iter().copied().collect()
    }

    pub fn select(&mut self, ids: &[i64]) {
        let visible = self.rows().map(id).collect::<BTreeSet<_>>();
        self.selected = ids
            .iter()
            .copied()
            .filter(|id| visible.contains(id))
            .collect();
    }

    fn rebuild_visible(&mut self) {
        self.visible = self
            .rows
            .iter()
            .enumerate()
            .filter_map(|(i, row)| self.filters.includes(row).then_some(i))
            .collect();
    }

    fn rebuild(&mut self) {
        self.rebuild_visible();
        let visible = self.rows().map(id).collect::<BTreeSet<_>>();
        self.selected.retain(|id| visible.contains(id));
        if self.selected.is_empty() {
            if let Some(&first) = self.visible.first() {
                self.selected.insert(id(&self.rows[first]));
            }
        }
    }
}

#[cfg(test)]
mod tests;
