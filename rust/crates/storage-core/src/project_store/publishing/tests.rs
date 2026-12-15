use super::{ChapterSelection, PublicationPlan, CREATE_UNCERTAIN};
use crate::project_store::ProjectStore;
use rusqlite::Connection;

fn fixture() -> ProjectStore {
    let conn = Connection::open_in_memory().unwrap();
    conn.execute_batch(r#"
        CREATE TABLE rulate_accounts(id INTEGER PRIMARY KEY,site_user_id INTEGER);
        CREATE TABLE projects(id INTEGER PRIMARY KEY,rulate_book_id INTEGER,rulate_url TEXT,account_id INTEGER);
        CREATE TABLE project_sources(id INTEGER PRIMARY KEY,project_id INTEGER);
        CREATE TABLE source_chapters(project_source_id INTEGER,chapter_index INTEGER,chapter_title TEXT,
            source_text TEXT,normalized_source_text TEXT,edited_source_text TEXT,parse_status TEXT,
            translated_text TEXT,translated_text_len INTEGER,translated_html TEXT,translation_status TEXT,
            translation_error TEXT,translation_source_hash TEXT,translation_revision_id INTEGER,
            publish_status TEXT,publish_error TEXT,rulate_chapter_id INTEGER,updated_at TEXT);
        CREATE TABLE source_rulate_links(project_id INTEGER,project_source_id INTEGER,
            source_chapter_index INTEGER,rulate_chapter_id INTEGER);
        INSERT INTO rulate_accounts VALUES(1,111);
        INSERT INTO projects VALUES(2,333,'https://tl.rulate.ru/book/333',1);
        INSERT INTO project_sources VALUES(3,2);
        INSERT INTO source_chapters VALUES(3,1,'Chapter 1','甲','','','saved','Текст',5,'<p>Текст</p>',
            'translated','','source1',1,'','',0,'');
        INSERT INTO source_chapters VALUES(3,2,'Chapter 2','乙','','','saved','Другой текст',12,'<p>Другой текст</p>',
            'translated','','source2',1,'','',0,'');
    "#).unwrap();
    ProjectStore { conn }
}

fn plan(store: &ProjectStore, index: i64) -> PublicationPlan {
    store
        .plan_publication(
            2,
            3,
            &[ChapterSelection {
                index,
                paid: false,
                delayed: false,
            }],
        )
        .unwrap()
}

#[test]
fn unknown_create_survives_failure_and_blocks_automatic_recreation() {
    let mut store = fixture();
    let plan = plan(&store, 1);
    let item = &plan.items[0];
    store.begin_publication(&plan, false).unwrap();
    store.start_remote_create(&plan.target, item).unwrap();
    assert!(store.start_remote_create(&plan.target, item).is_err());
    store
        .finish_publication_item(&plan.target, item, false, "lost receipt")
        .unwrap();
    let row = store.get_chapter(3, 1).unwrap();
    assert_eq!(row["publish_status"], "failed");
    assert!(row["publish_error"]
        .as_str()
        .unwrap()
        .starts_with(CREATE_UNCERTAIN));
    assert!(store
        .plan_publication(
            2,
            3,
            &[ChapterSelection {
                index: 1,
                paid: false,
                delayed: false
            }]
        )
        .is_err());
}

#[test]
fn known_remote_is_reused_and_stale_plan_is_rejected() {
    let mut store = fixture();
    let first = plan(&store, 1);
    let item = &first.items[0];
    store.begin_publication(&first, false).unwrap();
    store.start_remote_create(&first.target, item).unwrap();
    store
        .record_remote_created(&first.target, item, 45)
        .unwrap();
    store
        .finish_publication_item(&first.target, item, false, "editor error")
        .unwrap();
    let retry = plan(&store, 1);
    assert_eq!(retry.items[0].remote_id, 45);
    store.begin_publication(&retry, false).unwrap();
    assert_eq!(
        store
            .publication_remote(&retry.target, &retry.items[0])
            .unwrap(),
        45
    );
    store
        .conn
        .execute(
            "UPDATE source_chapters SET translated_text='new' WHERE chapter_index=1",
            [],
        )
        .unwrap();
    assert!(store
        .publication_remote(&retry.target, &retry.items[0])
        .is_err());
    let second = plan(&store, 2);
    assert_eq!(second.gaps[0]["chapter_index"], 1);
    assert!(store.begin_publication(&second, false).is_err());
}

#[test]
fn explicit_recovery_retains_only_the_unique_id_and_never_marks_published() {
    use super::recovery::RecoverySelection;
    let mut store = fixture();
    store
        .conn
        .execute_batch(
            "CREATE TABLE rulate_chapters(project_id INTEGER,rulate_chapter_id INTEGER,
         chapter_number INTEGER,chapter_title TEXT);
         INSERT INTO rulate_chapters VALUES(2,45,1,'Глава 1');
         INSERT INTO rulate_chapters VALUES(2,46,2,'Глава 2');",
        )
        .unwrap();
    let first = plan(&store, 1);
    store.begin_publication(&first, false).unwrap();
    store
        .start_remote_create(&first.target, &first.items[0])
        .unwrap();
    let selection = RecoverySelection {
        source: 3,
        index: 1,
        remote: 45,
        paid: false,
        delayed: false,
    };
    assert!(store.prepare_uncertain_recovery(2, 99, selection).is_err());
    assert!(store
        .prepare_uncertain_recovery(
            2,
            1,
            RecoverySelection {
                remote: 46,
                ..selection
            }
        )
        .is_err());
    let recovery = store.prepare_uncertain_recovery(2, 1, selection).unwrap();
    store
        .conn
        .execute("INSERT INTO source_rulate_links VALUES(2,3,2,45)", [])
        .unwrap();
    assert!(store.attach_uncertain_receipt(&recovery, 45).is_err());
    store
        .conn
        .execute("DELETE FROM source_rulate_links", [])
        .unwrap();
    store
        .conn
        .execute(
            "UPDATE source_chapters SET translated_text='changed' WHERE chapter_index=1",
            [],
        )
        .unwrap();
    assert!(store.attach_uncertain_receipt(&recovery, 45).is_err());
    store
        .conn
        .execute(
            "UPDATE source_chapters SET translated_text='Текст' WHERE chapter_index=1",
            [],
        )
        .unwrap();
    store.attach_uncertain_receipt(&recovery, 45).unwrap();
    let row = store.get_chapter(3, 1).unwrap();
    assert_eq!(row["publish_status"], "stopped");
    assert_eq!(row["rulate_chapter_id"], 45);
    assert_eq!(row["translated_text"], "Текст");
    assert!(store.attach_uncertain_receipt(&recovery, 45).is_err());
    assert_eq!(plan(&store, 1).items[0].remote_id, 45);
}
