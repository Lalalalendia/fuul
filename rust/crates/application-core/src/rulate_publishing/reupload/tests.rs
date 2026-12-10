use super::metadata;
use serde_json::json;

#[test]
fn remote_settings_must_survive_replacement() {
    let before = json!({"title":"old","status":"3","paid":true,"delayed":true,"schedule":[["post_open_1","date","text","2027-01-01",null]]});
    let mut after = before.clone();
    after["title"] = json!("new");
    assert!(metadata::verify(&before, &after, "new").is_ok());
    after["paid"] = json!(false);
    assert!(metadata::verify(&before, &after, "new").is_err());
    after = before.clone();
    after["title"] = json!("new");
    after["schedule"] = json!([]);
    assert!(metadata::verify(&before, &after, "new").is_err());
}
