//! One consistent, read-only snapshot of a reviewed manual publication.
//! Only the reviewed exact text and public target metadata leave the database.
use super::publication_review::{PublicationReview, ReviewRequest};
use crate::{open_read_only, project_store::ProjectStore, Result};
use serde_json::Value;
use std::path::Path;

pub struct Handoff {
    pub review: PublicationReview,
    pub documents: Vec<(String, String)>,
}

pub fn prepare_handoff(
    db: &Path,
    owner: i64,
    project: i64,
    selection: &ReviewRequest,
    now: &str,
    expected: &str,
) -> Result<Handoff> {
    let store = ProjectStore {
        conn: open_read_only(db)?,
    };
    let tx = store.conn.unchecked_transaction()?;
    if owner <= 0 || project <= 0 || store.get_project(project)?["account_id"] != owner {
        return Err("manual publication owner mismatch".into());
    }
    let handoff = match selection {
        ReviewRequest::Rulate(request)
            if request.account == owner && request.project == project =>
        {
            let (plan, review) = store.review_rulate(request)?;
            review.require(expected)?;
            if request.ads.active() {
                return Err(
                    "manual export cannot approve automatic advertisement placement".into(),
                );
            }
            let documents = plan
                .items
                .into_iter()
                .map(|item| (format!("chapter_{:06}.html", item.index), item.html))
                .collect();
            Handoff { review, documents }
        }
        ReviewRequest::Boosty(request) if request.project == project => {
            let review = store.review_boosty(request, now)?;
            review.require(expected)?;
            let documents = boosty_documents(&store, &review.summary)?;
            Handoff { review, documents }
        }
        _ => return Err("manual publication selection mismatch".into()),
    };
    tx.commit()?;
    Ok(handoff)
}

fn boosty_documents(store: &ProjectStore, summary: &Value) -> Result<Vec<(String, String)>> {
    let items = summary["items"]
        .as_array()
        .ok_or("missing reviewed posts")?;
    let mut documents = Vec::with_capacity(items.len());
    for item in items {
        let id = item["id"].as_i64().ok_or("invalid reviewed post ID")?;
        let post = store.boosty_post(id)?;
        let part = item["part"].as_i64().ok_or("invalid reviewed part")?;
        let body = post["body_text"]
            .as_str()
            .ok_or("missing reviewed post body")?;
        documents.push((format!("part_{part:06}_post_{id}.txt"), body.to_owned()));
    }
    Ok(documents)
}
