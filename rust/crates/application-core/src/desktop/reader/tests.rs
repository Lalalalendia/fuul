use super::AccountProjectLoader;
use std::thread;
use serde_json::json;
use std::{
    sync::{mpsc, Mutex},
    time::{Duration, Instant},
};

fn until(loader: &mut AccountProjectLoader, predicate: impl Fn(&AccountProjectLoader) -> bool) {
    let deadline = Instant::now() + Duration::from_secs(10);
    while !predicate(loader) {
        loader.poll();
        assert!(Instant::now() < deadline, "project reader test deadline");
        thread::sleep(Duration::from_millis(2));
    }
}

#[test]
fn rapid_a_b_a_coalesces_b_and_rejects_stale_a_even_with_same_account() {
    let (started, calls) = mpsc::channel();
    let (release, wait) = mpsc::channel::<i64>();
    let wait = Mutex::new(wait);
    let mut loader = AccountProjectLoader::with_reader(move |account| {
        started.send(account).unwrap();
        let id = wait
            .lock()
            .unwrap()
            .recv_timeout(Duration::from_secs(10))
            .unwrap();
        Ok(vec![
            json!({"id":id,"account_id":account,"rulate_book_id":id,"lifecycle_status":"active"}),
        ])
    });
    loader.request(Some(1)).unwrap();
    assert_eq!(calls.recv_timeout(Duration::from_secs(10)).unwrap(), 1);
    loader.request(Some(2)).unwrap();
    loader.request(Some(1)).unwrap();
    assert_eq!(loader.view().rows().count(), 0);
    assert!(calls.try_recv().is_err());
    release.send(10).unwrap();
    until(&mut loader, |l| {
        l.active.as_ref().is_some_and(|a| a.request.generation == 3)
    });
    assert_eq!(calls.recv_timeout(Duration::from_secs(10)).unwrap(), 1);
    assert_eq!(loader.view().rows().count(), 0);
    release.send(11).unwrap();
    until(&mut loader, |l| !l.busy());
    assert_eq!(loader.view().selected_ids(), [11]);
    assert!(loader.error().is_none());
}

#[test]
fn no_selection_discards_inflight_error_and_negative_account_is_not_legacy() {
    let mut loader = AccountProjectLoader::with_reader(|_| Err("fixture error".into()));
    loader.request(Some(0)).unwrap();
    loader.request(None).unwrap();
    until(&mut loader, |l| !l.busy());
    assert!(loader.view().account().is_none());
    assert!(loader.error().is_none());
    assert!(loader.request(Some(-1)).is_err());
    loader.request(Some(0)).unwrap();
    until(&mut loader, |l| !l.busy());
    assert_eq!(loader.error(), Some("fixture error"));
    assert_eq!(loader.view().rows().count(), 0);
}
