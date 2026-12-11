use super::{decode, BoostyDomEvidence};
use serde_json::json;

const FORM: &str = "https://boosty.to/owner/new-post";
const POST: &str = "https://boosty.to/owner/posts/abcdef1234";

#[test]
fn form_location_is_not_authenticated_identity() {
    assert!(decode::identity(&json!({"url":FORM}), "owner").is_err());
    for href in [
        "https://boosty.to/other",
        "https://evil.test/owner",
        "https://boosty.to/owner/new-post",
        "https://boosty.to/owner?next=1",
    ] {
        assert!(decode::identity(&json!({"url":FORM,"owner":href}), "owner").is_err());
    }
    let identity = decode::identity(
        &json!({"url":FORM,"owner":"https://boosty.to/OWNER/"}),
        "owner",
    )
    .unwrap();
    assert_eq!(identity.creator, "OWNER");
    assert!(identity.authenticated);
}

#[test]
fn receipt_requires_exact_permalink_title_and_scheduled_date() {
    let row = json!({
        "url":POST,"title":"Книга(17)","schedule":"10.01.2027, 18:05","alert":false
    });
    let receipt = decode::receipt(&row, POST, "owner").unwrap().unwrap();
    assert_eq!(receipt.url, POST);
    assert_eq!(receipt.title, "Книга(17)");
    assert_eq!(
        receipt
            .scheduled_at
            .unwrap()
            .format("%Y-%m-%dT%H:%M")
            .to_string(),
        "2027-01-10T18:05"
    );
    for (field, value) in [
        ("url", json!("https://boosty.to/other/posts/abcdef1234")),
        ("url", json!("https://boosty.to/owner/posts/abcdef5678")),
        ("schedule", json!("СЕЙЧАС")),
        ("schedule", json!("10 января")),
        ("alert", json!(true)),
    ] {
        let mut bad = row.clone();
        bad[field] = value;
        assert!(decode::receipt(&bad, POST, "owner").is_err());
    }
    let mut pending = row;
    pending["title"] = serde_json::Value::Null;
    assert!(decode::receipt(&pending, POST, "owner").unwrap().is_none());
}

#[test]
fn selector_contract_must_be_explicit_and_distinct() {
    let mut evidence = BoostyDomEvidence {
        owner_link: "#fixture-owner",
        post_root: "#fixture-post",
        post_title: ".title",
        post_schedule: ".schedule",
    };
    assert!(evidence.validate().is_ok());
    evidence.post_schedule = ".title";
    assert!(evidence.validate().is_err());
    evidence.post_schedule = "";
    assert!(evidence.validate().is_err());
}
