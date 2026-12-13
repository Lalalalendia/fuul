//! Scoped collection extension of the shared disposable write session.
use super::session::FixtureWriteSession;
use crate::Result;

impl FixtureWriteSession {
    /// Check the exact selected account, project, source and fixture binding
    /// before launching any browser work. The guarded append repeats the
    /// ownership and URL/domain checks inside the insertion transaction.
    pub fn collection_binding(
        &self,
        scope: (i64, i64),
        source: i64,
        url: &str,
        domain: &str,
        last_index: i64,
    ) -> Result<()> {
        let (account, project) = scope;
        if account < 0 || project <= 0 || source <= 0 || last_index <= 0 {
            return Err("invalid collection scope".into());
        }
        let owner = self.store.get_project(project)?;
        let binding = self.store.get_source(source)?;
        if owner["account_id"].as_i64() != Some(account)
            || binding["project_id"].as_i64() != Some(project)
            || binding["source_url"] != url
            || binding["domain"] != domain
            || !binding["catalog_kind"].is_null()
            || binding["toc_count"]
                .as_i64()
                .is_none_or(|toc| toc < last_index)
        {
            return Err("collection source outside selected fixture scope".into());
        }
        Ok(())
    }

    pub fn append_collected_source(
        &mut self,
        scope: (i64, i64),
        source: i64,
        url: &str,
        domain: &str,
        items: &[serde_json::Value],
    ) -> Result<Vec<i64>> {
        self.store
            .append_scoped_missing_source_chapters(source, Some(scope), url, domain, items)
    }
}
