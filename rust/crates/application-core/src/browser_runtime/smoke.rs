//! Explicit local-only live-browser check; does not open Rulate or use real accounts.
use super::{BrowserConfig, BrowserSession};
use serde_json::json;
use std::{env, fs, path::PathBuf};

#[test]
#[ignore = "requires an explicitly configured compatible ChromeDriver and installed Chrome"]
fn installed_chromium_roundtrip() {
    let driver = PathBuf::from(env::var_os("FUUL_CHROMEDRIVER").expect("FUUL_CHROMEDRIVER"));
    let chrome = env::var_os("FUUL_CHROME").map(PathBuf::from);
    let root = env::temp_dir().join(format!(
        "fuul-browser-smoke-{}-{}",
        std::process::id(),
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos()
    ));
    fs::create_dir(&root).unwrap();
    let mut session = BrowserSession::launch(BrowserConfig {
        driver,
        chrome,
        profiles_root: root.clone(),
        account: 1,
        login: "fixture".into(),
        headless: true,
    })
    .unwrap();
    let page = session.page().unwrap();
    page.navigate("data:text/html,<html><body><input id=x><iframe id=f srcdoc='<body>frame</body>'></iframe></body></html>",25_000).unwrap();
    let input = page
        .script("return document.getElementById('x');", Vec::new())
        .unwrap();
    page.fill(&input, "林月").unwrap();
    assert_eq!(
        page.script("return document.getElementById('x').value;", Vec::new())
            .unwrap(),
        "林月"
    );
    let frame = page
        .script("return document.getElementById('f');", Vec::new())
        .unwrap();
    assert_eq!(
        page.in_frame(
            &frame,
            "document.body.textContent=arguments[0]; return document.body.textContent;",
            vec![json!("fixture")]
        )
        .unwrap(),
        "fixture"
    );
    assert_eq!(
        page.script("return !!document.getElementById('x');", Vec::new())
            .unwrap(),
        true
    );
    session.close().unwrap();
    assert!(!root.join("acc_1_fixture/.lock").exists());
    fs::remove_dir_all(root).unwrap();
}
