//! End-to-end source fixture read -> application-core -> SQLite append.
use fuul_application_core::browser_runtime::{CandidateWorker, SourceLayout};
use fuul_storage_core::project_store::ProjectStore;
use serde_json::json;
use std::{env, fs, path::PathBuf};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

fn check_source(
    client: &mut CandidateWorker,
    store: &mut ProjectStore,
    source: i64,
    name: &str,
    origin: &str,
) -> Result<()> {
    let layout = SourceLayout::from_name(name).ok_or("unknown fixture layout")?;
    let before = store.chapters_range(source, 1, Some(9), false)?;
    assert_eq!(before.len(), 4);
    let chapters = [1, 2, 3, 4, 5, 6, 7, 8, 9];
    let first = client.collect_fixture_source(store, source, layout, &chapters)?;
    assert_eq!(
        first,
        json!({"ready":[1,7,9],"inserted":[7,9],"preserved":[1],"unavailable":[2,3,4,5,6,8]})
    );
    let after = store.chapters_range(source, 1, Some(9), false)?;
    assert_eq!(after.len(), 6);
    assert_eq!(&after[..4], before.as_slice());
    assert_eq!(after[4]["chapter_index"], 7);
    assert_eq!(after[4]["source_text"], format!("Local {name} chapter"));
    assert_eq!(after[5]["chapter_index"], 9);
    assert_eq!(
        after[5]["source_text"],
        "\u{957f}\u{7bc7}\u{6b63}\u{6587}\u{3002}".repeat(2048)
            + &"\u{672b}\u{5c3e}\u{6545}\u{4e8b}\u{3002}".repeat(2048)
    );
    assert_eq!(after[5]["text_len"], 20480);

    let second = client.collect_fixture_source(store, source, layout, &chapters)?;
    assert_eq!(
        second,
        json!({"ready":[1,7,9],"inserted":[],"preserved":[1,7,9],"unavailable":[2,3,4,5,6,8]})
    );
    let url = format!("{origin}/source/{name}");
    let domain = format!("{name}.com");
    let invalid = [
        json!({"chapter_index":8,"chapter_url":format!("{url}/8"),"source_text":"temporary"}),
        json!({"chapter_index":0,"chapter_url":format!("{url}/0"),"source_text":"invalid"}),
    ];
    assert!(store
        .append_missing_source_chapters(source, &url, &domain, &invalid)
        .is_err());
    assert!(store
        .append_missing_source_chapters(source, "wrong binding", &domain, &invalid[..1])
        .is_err());
    assert_eq!(store.chapters_range(source, 1, Some(9), false)?, after);
    println!("PASS {name}: confirmed append, complete row preservation, long text, repeat, rollback, binding");
    Ok(())
}

fn main() -> Result<()> {
    let mut args = env::args_os().skip(1);
    let worker = PathBuf::from(args.next().ok_or("missing worker executable")?);
    let origin = args.next().ok_or("missing origin")?;
    let origin = origin.to_str().ok_or("invalid origin")?;
    let path = PathBuf::from(args.next().ok_or("missing database path")?);
    let parent = path.parent().ok_or("missing database parent")?;
    if fs::read(parent.join(".fuul-test-profile"))? != b"disposable\n" {
        return Err("refusing non-fixture database".into());
    }
    let ids = args
        .map(|arg| arg.to_string_lossy().parse::<i64>())
        .collect::<std::result::Result<Vec<_>, _>>()?;
    if ids.len() != 3 {
        return Err("expected three fixture source IDs".into());
    }
    let mut store = ProjectStore::open_existing(&path)?;
    let mut client = CandidateWorker::launch(&worker, origin)?;
    for (name, id) in ["69shuba", "101kanshu", "101kks"].into_iter().zip(ids) {
        check_source(&mut client, &mut store, id, name, origin)?;
    }
    client.close()?;
    println!("PASS all three source-storage fixtures");
    Ok(())
}
