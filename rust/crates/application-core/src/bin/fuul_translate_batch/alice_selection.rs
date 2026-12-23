//! Optional existing Alice loopback adapter; no new bundled runtime or writes.
//! One explicitly approved request, no redirect, proxy, fallback or retry.
use fuul_source_core::quality::literary::Plan;
use fuul_storage_core::{
    project_store::{desktop_read::chapter_view, ProjectGlossary},
    workspace_profile, Result,
};
use reqwest::{Client, Response};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    io::{self, Read},
    path::Path,
    time::Duration,
};

const BASE: &str = "http://127.0.0.1:8765";
const MAX_RESPONSE: usize = 512 * 1024;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    chapter: i64,
    revision: String,
    selection: String,
    consent: String,
}

fn request() -> Result<Request> {
    let mut bytes = Vec::new();
    io::stdin().lock().take(65537).read_to_end(&mut bytes)?;
    if bytes.len() > 65536 {
        return Err("oversized Alice selection request".into());
    }
    let input: Request = serde_json::from_slice(&bytes)?;
    if input.consent != "SEND_SELECTED_TEXT_TO_LOCAL_ALICE_ONCE"
        || input.chapter <= 0
        || input.revision.len() != 64
    {
        return Err("explicit Alice selection consent and chapter revision required".into());
    }
    Ok(input)
}

async fn bounded(mut response: Response) -> Result<Value> {
    if !response.status().is_success()
        || response
            .content_length()
            .is_some_and(|n| n > MAX_RESPONSE as u64)
    {
        return Err("Alice adapter did not return a bounded successful response".into());
    }
    let mut body = Vec::new();
    while let Some(chunk) = response.chunk().await? {
        if chunk.len() > MAX_RESPONSE - body.len() {
            return Err("oversized Alice adapter response".into());
        }
        body.extend_from_slice(&chunk);
    }
    Ok(serde_json::from_slice(&body)?)
}

fn model_present(value: &Value) -> bool {
    value["data"]
        .as_array()
        .is_some_and(|models| models.iter().any(|row| row["id"] == "alice"))
}

fn answer(value: &Value) -> Result<&str> {
    let choices = value["choices"].as_array().ok_or("invalid Alice choices")?;
    if value["model"] != "alice"
        || choices.len() != 1
        || choices[0]["finish_reason"] != "stop"
        || choices[0]["message"]["role"] != "assistant"
    {
        return Err("Alice response incomplete or wrong model".into());
    }
    choices[0]["message"]["content"]
        .as_str()
        .ok_or_else(|| "missing Alice response text".into())
}

async fn send(prompt: String) -> Result<String> {
    let client = Client::builder()
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .retry(reqwest::retry::never())
        .connect_timeout(Duration::from_secs(3))
        .timeout(Duration::from_secs(370))
        .build()?;
    let models = bounded(
        client
            .get(format!("{BASE}/v1/models"))
            .timeout(Duration::from_secs(5))
            .send()
            .await?,
    )
    .await?;
    if !model_present(&models) {
        return Err("local Alice adapter unavailable".into());
    }
    let value = bounded(
        client
            .post(format!("{BASE}/v1/chat/completions"))
            .json(&json!({
                "model":"alice","stream":false,
                "messages":[{"role":"user","content":prompt}]
            }))
            .send()
            .await?,
    )
    .await?;
    Ok(answer(&value)?.to_owned())
}

fn locks(glossary: &ProjectGlossary) -> Vec<String> {
    let mut terms = Vec::new();
    for row in glossary.rows() {
        if let Some(term) = row["rus"].as_str() {
            terms.push(term.to_owned());
        }
    }
    for (_, rules) in glossary.versions() {
        if let Some(rules) = rules.as_array() {
            for rule in rules {
                for field in ["rus", "translation"] {
                    if let Some(term) = rule["override"][field].as_str() {
                        terms.push(term.to_owned());
                    }
                }
            }
        }
    }
    terms
}

pub(super) async fn run(root: &Path, scope: [i64; 3]) -> Result<Value> {
    if !workspace_profile::is_live(root)? {
        return Err("Alice requires an admitted live profile".into());
    }
    let input = request()?;
    let db = root.join("projects.sqlite3");
    let [account, project, source] = scope;
    let read = || chapter_view::translation_snapshot(&db, account, project, source, input.chapter);
    let glossary = || ProjectGlossary::load(&db, [account, project, source, input.chapter]);
    let snapshot = read()?;
    if snapshot["revision"] != input.revision {
        return Err("saved translation changed before Alice review".into());
    }
    let html = snapshot["chapter"]["translated_html"]
        .as_str()
        .ok_or("no saved HTML")?;
    let initial = glossary()?;
    let plan = Plan::new(html, &input.selection, &locks(&initial))?;
    let raw = send(plan.prompt()).await?;
    if read()?["revision"] != input.revision || glossary()?.revision() != initial.revision() {
        return Err("translation or glossary changed during Alice review".into());
    }
    let mut result = plan.validate(&raw)?;
    result["scope"] = json!(scope);
    result["chapter"] = json!(input.chapter);
    result["revision"] = json!(input.revision);
    result["cache_written"] = json!(false);
    Ok(result)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejects_incomplete_or_wrong_model_responses() {
        let good = json!({"model":"alice","choices":[{"finish_reason":"stop",
            "message":{"role":"assistant","content":"{}"}}]});
        assert_eq!(answer(&good).unwrap(), "{}");
        let mut bad = good.clone();
        bad["choices"][0]["finish_reason"] = json!("length");
        assert!(answer(&bad).is_err());
        bad = good;
        bad["model"] = json!("other");
        assert!(answer(&bad).is_err());
        assert!(model_present(&json!({"data":[{"id":"alice"}]})));
        assert!(!model_present(&json!({"data":[{"id":"other"}]})));
    }
}
