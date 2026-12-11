//! Explicit local Chromium fixture. No Boosty account or network is needed.
use super::{BoostyForm, TagResult};
use crate::{
    boosty_publishing::{Access, Control},
    browser_runtime::{BrowserConfig, BrowserSession},
};
use chrono::NaiveDateTime;
use std::{env, fs, path::PathBuf, time::SystemTime};

struct Clock;
impl Control for Clock {
    fn stopped(&self) -> bool {
        false
    }
    fn local_now(&self) -> NaiveDateTime {
        NaiveDateTime::parse_from_str("2027-01-09T12:00", "%Y-%m-%dT%H:%M").unwrap()
    }
}

#[test]
#[ignore = "requires installed Chrome and compatible FUUL_CHROMEDRIVER"]
fn local_form_native_controls_and_unicode_editor() {
    let driver = PathBuf::from(env::var_os("FUUL_CHROMEDRIVER").unwrap());
    let root = env::temp_dir().join(format!(
        "fuul-boosty-native-{}-{}",
        std::process::id(),
        SystemTime::now()
            .duration_since(SystemTime::UNIX_EPOCH)
            .unwrap()
            .as_nanos()
    ));
    fs::create_dir(&root).unwrap();
    let mut session = BrowserSession::launch(BrowserConfig {
        driver,
        chrome: env::var_os("FUUL_CHROME").map(PathBuf::from),
        profiles_root: root.clone(),
        account: 1,
        login: "boosty-fixture".into(),
        headless: true,
    })
    .unwrap();
    let page = session.page().unwrap();
    page.navigate(
        "data:text/html,<!doctype html><meta charset=utf-8><body>",
        25_000,
    )
    .unwrap();
    page.script(include_str!("fixture.js"), Vec::new()).unwrap();
    // The local fixture is reachable only from this test; production open()
    // never accepts data URLs.
    let form = BoostyForm {
        page,
        url: page.url().unwrap(),
    };
    assert_eq!(form.title_limit().unwrap(), Some(30));
    assert_eq!(form.set_title("Книга 🐼(17)").unwrap(), "Книга 🐼(17)");
    for mode in [
        Access::Once,
        Access::SubscribersOrOnce,
        Access::Public,
        Access::Subscribers,
    ] {
        form.set_access(mode).unwrap();
        assert_eq!(form.read_access().unwrap(), mode);
    }
    let levels = form.discover_levels().unwrap();
    assert_eq!(levels.len(), 2);
    assert_eq!(levels[1]["remote_key"], "premium");
    assert_eq!(form.read_level().unwrap(), "Базовый");
    form.set_level("Премиум").unwrap();
    assert_eq!(form.read_level().unwrap(), "Премиум");
    let target = NaiveDateTime::parse_from_str("2027-02-10T18:05", "%Y-%m-%dT%H:%M").unwrap();
    assert_eq!(form.read_schedule().unwrap(), None);
    form.set_schedule(target, &Clock).unwrap();
    assert_eq!(form.read_schedule().unwrap(), Some(target));
    assert_eq!(
        form.set_optional_tag("Книга 🐼").unwrap(),
        TagResult::Applied("Книга 🐼".into())
    );
    let lines = ["林月", "", "Глава 🐼"].map(str::to_owned);
    form.set_body(&lines, &Clock).unwrap();
    assert_eq!(form.read_body().unwrap(), lines);
    assert!(form.set_body(&lines, &Clock).is_err());
    session.close().unwrap();
    fs::remove_dir_all(root).unwrap();
}
