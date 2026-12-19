//! Persist the confirmed source URL from the exact account-owned edit/info form.
use super::{scope, SyncScope};
use crate::{
    project_store::{normalize_source_url, ProjectStore},
    Result,
};
use rusqlite::{params, TransactionBehavior};
use serde_json::{json, Value};

fn normalized(raw: &str) -> Result<(String, String)> {
    let raw = raw.trim();
    if raw.is_empty() {
        return Ok((String::new(), String::new()));
    }
    if raw.len() > 4096 || raw.chars().any(|c| c.is_whitespace() || c.is_control()) {
        return Err("invalid source URL".into());
    }
    let authority = raw
        .split_once("://")
        .map(|(_, rest)| rest.split(['/', '?', '#']).next().unwrap_or(""))
        .ok_or("missing source URL authority")?;
    if authority.contains('@') {
        return Err("source URLs must not contain credentials".into());
    }
    let url = normalize_source_url(raw)?;
    if !url.starts_with("https://") && !url.starts_with("http://") {
        return Err("source URL is not HTTP(S)".into());
    }
    let domain = url
        .split_once("://")
        .map(|(_, rest)| rest.split('/').next().unwrap_or(""))
        .unwrap_or("")
        .split(':')
        .next()
        .unwrap_or("");
    if domain.is_empty() {
        return Err("source host is missing".into());
    }
    let domain = domain.strip_prefix("www.").unwrap_or(domain).to_owned();
    Ok((url, domain))
}

fn titles(value: &Value) -> Result<Vec<String>> {
    let rows = value.as_array().ok_or("missing alternate titles")?;
    if rows.len() > 100 {
        return Err("too many alternate titles".into());
    }
    let mut result = Vec::new();
    for row in rows {
        let title = row.as_str().ok_or("invalid alternate title")?.trim();
        if title.len() > 4096 {
            return Err("alternate title exceeds limit".into());
        }
        if !title.is_empty() && !result.iter().any(|s| s == title) {
            result.push(title.to_owned());
        }
    }
    Ok(result)
}

impl ProjectStore {
    pub fn record_rulate_source(
        &mut self,
        scope: &SyncScope,
        observation: &Value,
    ) -> Result<Value> {
        let (url, domain) = normalized(
            observation["url"]
                .as_str()
                .ok_or("source URL field not observed")?,
        )?;
        let titles = titles(&observation["titles"])?;
        let status = if url.is_empty() {
            "empty_source"
        } else {
            "found"
        };
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        scope::current(&tx, scope)?;
        tx.execute(
            "INSERT INTO rulate_source_discovery(account_id,project_id,rulate_book_id,
             source_url,source_domain,alt_titles_json,scan_status,last_error,scanned_at)
             VALUES(?1,?2,?3,?4,?5,?6,?7,'',CURRENT_TIMESTAMP)
             ON CONFLICT(account_id,rulate_book_id) DO UPDATE SET
               project_id=excluded.project_id,source_url=excluded.source_url,
               source_domain=excluded.source_domain,alt_titles_json=excluded.alt_titles_json,
               scan_status=excluded.scan_status,last_error='',scanned_at=CURRENT_TIMESTAMP",
            params![
                scope.account,
                scope.project,
                scope.book,
                url,
                domain,
                serde_json::to_string(&titles)?,
                status
            ],
        )?;
        tx.commit()?;
        Ok(json!({"mode":"discovery","status":status,"url":url,"titles":titles}))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_observed_http_urls_and_bounded_alternate_titles() {
        assert_eq!(
            normalized(" https://www.101kks.com/book/42.html ").unwrap(),
            (
                "https://www.101kks.com/book/42.html".into(),
                "101kks.com".into()
            )
        );
        assert_eq!(normalized("").unwrap(), (String::new(), String::new()));
        for invalid in [
            "file:///tmp/a",
            "javascript:alert(1)",
            "https://u:p@site.test/x",
        ] {
            assert!(normalized(invalid).is_err());
        }
        assert_eq!(
            titles(&json!(["A", "A", " ", "B"])).unwrap(),
            vec!["A", "B"]
        );
        assert!(titles(&json!(["A", 2])).is_err());
    }
}
