use super::{inspect, normalize, stat_url};
use serde_json::json;

fn dom() -> serde_json::Value {
    json!({
        "url":"https://erolate.org/users/559/stat/",
        "ready":true,"blocked":false,"paging":false,
        "records":[
            {"href":"/book/20/?ref=999","title":"Original / Русское   название"},
            {"href":"https://erolate.org/book/20","title":"Русское название"},
            {"href":"book/21","title":"Second"},
            {"href":"https://erolate.org.evil.test/book/22","title":"Foreign"},
            {"href":"http://erolate.org/book/23","title":"HTTP"},
            {"href":"https://erolate.org@evil.test/book/24","title":"Wrong host"},
            {"href":"https://name@erolate.org/book/25","title":"Credentials"},
            {"href":"/book/0","title":"Invalid"}
        ]
    })
}

#[test]
fn scoped_stats_and_normalized_links() {
    let observation = inspect(559, &dom()).unwrap();
    assert_eq!(observation.books.len(), 2);
    assert_eq!(observation.books[0].book_id, 20);
    assert_eq!(observation.books[0].title, "Русское название");
    assert_eq!(observation.books[1].book_id, 21);
    assert!(!observation.paging);
    assert_eq!(stat_url(559).unwrap(), "https://erolate.org/users/559/stat");
    assert!(stat_url(0).is_err());
}

#[test]
fn empty_conflict_redirect_and_challenge_fail_closed() {
    assert!(inspect(560, &dom()).is_err());
    let mut value = dom();
    value["blocked"] = json!(true);
    assert!(inspect(559, &value).is_err());
    value["blocked"] = json!(false);
    value["url"] = json!("https://erolate.org/users/559/stat?page=2");
    assert!(inspect(559, &value).is_err());
    assert!(normalize(&[]).is_err());
    let rows = json!([
        {"href":"/book/1","title":"A"},
        {"href":"/book/1","title":"B"}
    ]);
    assert!(normalize(rows.as_array().unwrap()).is_err());
}

#[test]
fn pagination_is_visible_to_approval_gate() {
    let mut value = dom();
    value["paging"] = json!(true);
    assert!(inspect(559, &value).unwrap().paging);
}
