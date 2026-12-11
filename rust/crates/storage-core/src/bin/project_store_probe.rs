//! Fixed operation adapter; no arbitrary SQL and no unmarked profile writes.
use fuul_storage_core::{project_store::ProjectStore, Result};
use serde_json::{json, Value};
use std::{
    env,
    io::{self, BufRead},
    path::PathBuf,
};
fn id(v: &Value, key: &str) -> Result<i64> {
    v[key]
        .as_i64()
        .ok_or_else(|| format!("missing integer {key}").into())
}
fn text<'a>(v: &'a Value, key: &str) -> Result<&'a str> {
    v[key]
        .as_str()
        .ok_or_else(|| format!("missing string {key}").into())
}
fn flag(v: &Value, key: &str) -> Result<bool> {
    v[key]
        .as_bool()
        .ok_or_else(|| format!("missing flag {key}").into())
}
fn indexes(v: &Value) -> Result<Vec<i64>> {
    v["indexes"]
        .as_array()
        .ok_or("missing indexes")?
        .iter()
        .map(|n| n.as_i64().ok_or_else(|| "invalid index".into()))
        .collect()
}
fn publication_fixture(store: &mut ProjectStore, v: &Value) -> Result<Value> {
    use fuul_storage_core::project_store::publishing::ChapterSelection;
    let project = id(v, "project")?;
    let source = id(v, "source")?;
    let index = id(v, "index")?;
    let remote = id(v, "remote")?;
    let plan = store.plan_publication(
        project,
        source,
        &[ChapterSelection {
            index,
            paid: flag(v, "paid")?,
            delayed: flag(v, "delayed")?,
        }],
    )?;
    store.begin_publication(&plan, true)?;
    let item = plan
        .items
        .first()
        .ok_or("missing selected fixture chapter")?;
    if remote > 0 && item.remote_id == 0 {
        store.start_remote_create(&plan.target, item)?;
        store.record_remote_created(&plan.target, item, remote)?;
    } else if remote != item.remote_id {
        return Err("fixture remote ID mismatch".into());
    }
    match text(v, "terminal")? {
        "published" => store.record_verified_publication(&plan.target, item, remote)?,
        "failed" => {
            store.finish_publication_item(&plan.target, item, false, "fixture save failure")?
        }
        "stopped" => store.finish_publication_item(
            &plan.target,
            item,
            true,
            "Выкладка остановлена пользователем",
        )?,
        _ => return Err("unknown terminal state".into()),
    }
    store.get_chapter(source, index)
}

fn reupload_fixture(store: &mut ProjectStore, v: &Value) -> Result<Value> {
    use fuul_storage_core::project_store::publishing::ReuploadSelection;
    let project = id(v, "project")?;
    let remote_id = id(v, "remote")?;
    let selection = if flag(v, "file")? {
        ReuploadSelection::File {
            remote_id,
            title: text(v, "title")?.to_owned(),
            html: text(v, "html")?.to_owned(),
        }
    } else {
        ReuploadSelection::Linked { remote_id }
    };
    let plan = store.plan_reupload(project, id(v, "account")?, &[selection])?;
    let item = &plan.items()[0];
    store.record_verified_reupload(&plan, item)?;
    Ok(json!({"title":item.title(),"html":item.html()}))
}

fn sync_fixture(store: &mut ProjectStore, v: &Value) -> Result<Value> {
    use fuul_storage_core::project_store::publishing::sync::TextObservation;
    let project = id(v, "project")?;
    let scope = store.sync_scope(project, id(v, "account")?)?;
    if v["op"] == "sync_toc" {
        store.apply_rulate_snapshot(&scope, &v["snapshot"], true)?;
    } else {
        let targets = store.rulate_text_targets(&scope)?;
        let target = targets
            .into_iter()
            .find(|t| t.id() == v["remote"].as_i64().unwrap_or(0))
            .ok_or("missing fixture text target")?;
        let observation = if v["success"] == true {
            TextObservation::Saved(target, text(v, "html")?.to_owned())
        } else {
            TextObservation::Failed(target, text(v, "error")?.to_owned())
        };
        store.apply_rulate_text_batch(&scope, &[observation])?;
    }
    store.rulate_sync_counts(project)
}

fn ad_fixture(store: &mut ProjectStore, v: &Value) -> Result<Value> {
    use fuul_storage_core::project_store::advertising::AdSettingsPatch;
    let account = id(v, "account")?;
    match text(v, "op")? {
        "ad_settings" => store.save_ad_settings(
            account,
            &AdSettingsPatch {
                mode: v["mode"].as_str().map(str::to_owned),
                minimum: v["minimum"].as_i64(),
                projects: v["changes"].as_array().cloned().unwrap_or_default(),
            },
        ),
        "ad_pool" => Ok(json!(store.ad_candidates(account, id(v, "project")?)?)),
        "ad_counts" => store.ad_counts(id(v, "project")?),
        "ad_write" => {
            let task = store.plan_chapter_ad(account, id(v, "project")?, id(v, "remote")?)?;
            store.begin_ad_write(&task)?;
            let id = store.record_verified_ad(&task, "create")?;
            Ok(json!(id))
        }
        "ad_bulk" => {
            let plan = store.plan_bulk_ads(
                account,
                &indexes(&json!({"indexes":v["owners"]}))?,
                &indexes(&json!({"indexes":v["advertised"]}))?,
                text(v, "position")?,
            )?;
            Ok(json!(plan
                .tasks
                .iter()
                .map(|t| json!({
                    "owner":t.owner(),"chapter":t.chapter(),"html":t.html(),"chosen":t.chosen()
                }))
                .collect::<Vec<_>>()))
        }
        _ => Err("unknown ad fixture".into()),
    }
}

fn boosty_txt_fixture(v: &Value) -> Result<Value> {
    use fuul_storage_core::project_store::boosty::{export_boosty_parts_txt, TxtExportOptions};
    let root = PathBuf::from(env::args_os().nth(1).ok_or("missing database path")?);
    let root = root
        .parent()
        .ok_or("missing disposable profile")?
        .join("txt-fixture");
    let levels = std::collections::BTreeMap::new();
    let options = TxtExportOptions {
        book_title: text(v, "book_title")?,
        rulate_book_id: 123,
        creator_slug: "fixture-creator",
        project_id: 6,
        account_id: 2,
        timestamp: "20300101_120000",
        level_names: &levels,
    };
    let result = export_boosty_parts_txt(
        v["rows"].as_array().ok_or("missing rows")?,
        &root,
        &options,
        |_, _| Ok(()),
    )?;
    let mut files = std::collections::BTreeMap::new();
    for entry in std::fs::read_dir(&result.directory)? {
        let entry = entry?;
        files.insert(
            entry
                .file_name()
                .into_string()
                .map_err(|_| "invalid filename")?,
            std::fs::read_to_string(entry.path())?,
        );
    }
    std::fs::remove_dir_all(result.directory)?;
    Ok(json!({"part_count":result.part_count,"char_count":result.char_count,"files":files}))
}

fn boosty_inventory_fixture(store: &ProjectStore, v: &Value) -> Result<Value> {
    use fuul_source_core::boosty::{compact_chapter_ranges, next_unplanned_chapter_run};
    let values = || serde_json::from_value::<Vec<i64>>(v["values"].clone());
    Ok(match text(v, "op")? {
        "boosty_summary" => json!(store.boosty_book_summaries(v["owner"].as_i64())?),
        "boosty_overview" => {
            let mut rows = store.boosty_book_overviews()?;
            rows.sort_by_key(|r| r["project_id"].as_i64());
            json!(rows)
        }
        "boosty_detail" => store.boosty_book_detail(id(v, "project")?, None)?,
        "boosty_compact" => json!(compact_chapter_ranges(&values()?)),
        "boosty_run" => json!(next_unplanned_chapter_run(&values()?)?),
        _ => return Err("unknown Boosty inventory fixture".into()),
    })
}

fn boosty_manager_fixture(store: &mut ProjectStore, v: &Value) -> Result<Value> {
    use fuul_storage_core::project_store::boosty::ExternalPost;
    match text(v, "op")? {
        "boosty_link" => {
            store.link_boosty_post(
                id(v, "post")?,
                text(v, "url")?,
                flag(v, "confirmed")?,
                text(v, "state")?,
            )?;
            Ok(Value::Null)
        }
        "boosty_reschedule" => {
            store.reschedule_boosty_post(id(v, "post")?, text(v, "when")?, text(v, "now")?)?;
            Ok(Value::Null)
        }
        "boosty_delete" => {
            store.delete_boosty_ready_post(id(v, "post")?)?;
            Ok(Value::Null)
        }
        "boosty_external" => store.record_boosty_external_post(&ExternalPost {
            project: id(v, "project")?,
            creator: text(v, "slug")?,
            url: text(v, "url")?,
            title: text(v, "title")?,
            part: id(v, "part")?,
            first: id(v, "first")?,
            last: id(v, "last")?,
            confirmed: flag(v, "confirmed")?,
            state: text(v, "state")?,
            scheduled_at: v["when"].as_str().unwrap_or(""),
            notes: "",
        }),
        "boosty_external_confirm" => {
            store.confirm_boosty_external_post(id(v, "external")?, true)?;
            Ok(Value::Null)
        }
        "boosty_headers" => Ok(json!(
            store.boosty_post_headers(id(v, "project")?, v["account"].as_i64())?
        )),
        "boosty_external_list" => Ok(json!(
            store.boosty_external_posts(id(v, "project")?, v["account"].as_i64())?
        )),
        _ => Err("unknown Boosty manager fixture".into()),
    }
}

fn boosty_settings_fixture(store: &mut ProjectStore, v: &Value) -> Result<Value> {
    use fuul_storage_core::project_store::boosty::BoostyProjectSettings;
    match text(v, "op")? {
        "boosty_get_settings" => store.boosty_project_settings(id(v, "project")?),
        "boosty_assign" => {
            store.assign_boosty_book_account(id(v, "project")?, id(v, "account")?)?;
            Ok(Value::Null)
        }
        "boosty_require" => {
            store.require_boosty_book_account(id(v, "project")?, id(v, "account")?)?;
            Ok(Value::Null)
        }
        "boosty_eligible" => Ok(json!(store.boosty_eligible_books(id(v, "account")?)?)),
        "boosty_save_settings" => store.save_boosty_project_settings(&BoostyProjectSettings {
            project_id: id(v, "project")?,
            account_id: id(v, "account")?,
            start_chapter_index: id(v, "start")?,
            first_part_number: id(v, "part")?,
            char_limit: id(v, "limit")?,
            access_mode: text(v, "access")?.to_owned(),
            subscription_level_id: v["level"].as_i64(),
            first_publish_at: text(v, "date")?.to_owned(),
            interval_days: id(v, "interval")?,
            enabled: flag(v, "enabled")?,
        }),
        _ => Err("unknown Boosty settings fixture".into()),
    }
}

fn boosty_fixture(store: &mut ProjectStore, v: &Value) -> Result<Value> {
    use fuul_source_core::boosty::{build_plan, PlanSettings};
    use fuul_storage_core::project_store::boosty::{Outcome, PreviewRequest};
    match text(v, "op")? {
        "boosty_account" => store.ensure_boosty_account(text(v, "slug")?, text(v, "profile")?),
        "boosty_auth" => {
            store.boosty_auth_status(id(v, "account")?, text(v, "status")?)?;
            Ok(Value::Null)
        }
        "boosty_levels" => Ok(json!(store.replace_boosty_levels(
            id(v, "account")?,
            v["levels"].as_array().ok_or("missing levels")?
        )?)),
        "boosty_plan" => {
            let settings: PlanSettings = serde_json::from_value(v["settings"].clone())?;
            let posts = build_plan(&settings, v["rows"].as_array().ok_or("missing rows")?)?;
            Ok(json!(store.merge_boosty_plan(settings.project_id, &posts)?))
        }
        "boosty_preview" => {
            let settings: PlanSettings = serde_json::from_value(v["settings"].clone())?;
            Ok(json!(store.preview_boosty(&PreviewRequest {
                settings,
                start: id(v, "start")?,
                end: v["end"].as_i64()
            })?))
        }
        "boosty_upload" => {
            let claim = store.claim_boosty_post(id(v, "post")?, id(v, "account")?)?;
            match text(v, "outcome")? {
                "interrupted" => {}
                "uncertain" => {
                    store.finish_boosty_post(&claim, Outcome::Uncertain("fixture review"))?
                }
                "cancelled" => store.finish_boosty_post(&claim, Outcome::CancelledBeforeClick)?,
                "failed" => store
                    .finish_boosty_post(&claim, Outcome::FailedBeforeClick("fixture form error"))?,
                "scheduled" => store.finish_boosty_post(
                    &claim,
                    Outcome::Confirmed {
                        url: text(v, "url")?,
                        scheduled: true,
                    },
                )?,
                _ => return Err("unknown fixture outcome".into()),
            }
            store.boosty_post(id(v, "post")?)
        }
        "boosty_recover" => Ok(json!(store.recover_boosty_uploads()?)),
        "boosty_retry" => {
            store.retry_boosty_after_review(id(v, "post")?, true)?;
            Ok(Value::Null)
        }
        "boosty_posts" => Ok(json!(store.boosty_posts(id(v, "project")?)?)),
        _ => Err("unknown Boosty fixture".into()),
    }
}

fn execute(store: &mut ProjectStore, v: &Value) -> Result<Value> {
    Ok(match text(v, "op")? {
        "boosty_txt" => boosty_txt_fixture(v)?,
        "import_ready" => store.import_prepared_chapter_translations(
            id(v, "source")?,
            v["items"]
                .as_array()
                .ok_or("missing selected ready chapters")?,
        )?,
        "publication_fixture" => publication_fixture(store, v)?,
        "reupload_fixture" => reupload_fixture(store, v)?,
        "sync_toc" | "sync_text" => sync_fixture(store, v)?,
        "ad_settings" | "ad_pool" | "ad_counts" | "ad_write" | "ad_bulk" => ad_fixture(store, v)?,
        "boosty_summary" | "boosty_overview" | "boosty_detail" | "boosty_compact"
        | "boosty_run" => boosty_inventory_fixture(store, v)?,
        "boosty_link"
        | "boosty_reschedule"
        | "boosty_delete"
        | "boosty_external"
        | "boosty_external_confirm"
        | "boosty_headers"
        | "boosty_external_list" => boosty_manager_fixture(store, v)?,
        "boosty_get_settings"
        | "boosty_assign"
        | "boosty_require"
        | "boosty_eligible"
        | "boosty_save_settings" => boosty_settings_fixture(store, v)?,
        "boosty_account" | "boosty_auth" | "boosty_levels" | "boosty_plan" | "boosty_preview"
        | "boosty_upload" | "boosty_recover" | "boosty_retry" | "boosty_posts" => {
            boosty_fixture(store, v)?
        }
        "accounts" => json!(store.list_accounts()?),
        "add_account" => json!(store.add_account(
            text(v, "login")?,
            id(v, "site_id")?,
            text(v, "url")?,
            text(v, "agent")?
        )?),
        "projects" => json!(store.list_project_ids(v["account"].as_i64())?),
        "desktop_projects" => {
            let db = PathBuf::from(env::args_os().nth(1).ok_or("missing database path")?);
            json!(
                fuul_storage_core::project_store::desktop_read::account_projects(
                    &db,
                    id(v, "account")?,
                )?
            )
        }
        "project" => store.get_project(id(v, "project")?)?,
        "add_project" => json!(store.add_project(
            id(v, "book")?,
            text(v, "url")?,
            text(v, "title")?,
            id(v, "account")?,
            id(v, "count")?
        )?),
        "pin" => {
            store.set_pinned(id(v, "project")?, flag(v, "value")?)?;
            Value::Null
        }
        "lifecycle" => {
            store.set_lifecycle(id(v, "project")?, text(v, "value")?)?;
            Value::Null
        }
        "prompt" => store.get_prompt(id(v, "project")?)?,
        "save_prompt" => {
            store.save_prompt(id(v, "project")?, text(v, "name")?, text(v, "text")?)?;
            Value::Null
        }
        "sources" => json!(store.list_sources(id(v, "project")?)?),
        "chapters" => json!(store.list_chapters(id(v, "source")?)?),
        "chapter" => store.get_chapter(id(v, "source")?, id(v, "index")?)?,
        "edit_source" => {
            store.save_source_edit(id(v, "source")?, id(v, "index")?, text(v, "text")?)?;
            Value::Null
        }
        "auto_check" => {
            store.set_auto_check(id(v, "source")?, flag(v, "value")?)?;
            Value::Null
        }
        "glossary" => json!(store.list_glossary(id(v, "project")?)?),
        "replace_glossary" => json!(store.replace_glossary(
            id(v, "project")?,
            v["items"].as_array().ok_or("missing glossary")?
        )?),
        "save_source" => json!(store.save_source_chapters(
            id(v, "source")?,
            v["items"].as_array().ok_or("missing chapters")?
        )?),
        "range" => json!(store.chapters_range(
            id(v, "source")?,
            id(v, "start")?,
            v["end"].as_i64(),
            flag(v, "saved")?
        )?),
        "by_indexes" => {
            json!(store.chapters_by_indexes(id(v, "source")?, &indexes(v)?, flag(v, "saved")?)?)
        }
        "save_translations" => {
            let items = v["items"]
                .as_array()
                .ok_or("missing translations")?
                .iter()
                .map(fuul_storage_core::project_store::PreparedTranslation::from_prepared_payload)
                .collect::<Result<Vec<_>>>()?;
            json!(store.save_prepared_translations(id(v, "source")?, &items)?)
        }
        "edit_translation" => {
            store.save_prepared_edit(
                id(v, "source")?,
                id(v, "index")?,
                text(v, "html")?,
                text(v, "text")?,
            )?;
            Value::Null
        }
        "cleanup_translation" => {
            store.save_translation_cleanup(
                id(v, "source")?,
                id(v, "index")?,
                text(v, "html")?,
                text(v, "text")?,
            )?;
            Value::Null
        }
        "clear_translation" => {
            store.clear_translation(id(v, "source")?, id(v, "index")?)?;
            Value::Null
        }
        "translated_texts" => json!(store.translated_texts(id(v, "source")?)?),
        "mark_failed" => json!(store.mark_translation_failed(
            id(v, "source")?,
            &indexes(v)?,
            text(v, "error")?
        )?),
        "retryable" => json!(store.retryable_failed_indexes(id(v, "source")?, &indexes(v)?)?),
        "normalize_url" => json!(fuul_storage_core::project_store::normalize_source_url(
            text(v, "url")?
        )?),
        "url_identity" => json!(fuul_storage_core::project_store::source_url_identity(
            text(v, "url")?
        )?),
        "bind_source" => json!(store.bind_source(
            fuul_storage_core::project_store::SourceBinding {
                project: id(v, "project")?,
                book: id(v, "book")?,
                url: text(v, "url")?,
                domain: text(v, "domain")?,
                external_id: text(v, "external_id")?,
                toc_count: id(v, "toc")?,
                chrome: "",
                profile: ""
            }
        )?),
        "get_source" => store.get_source(id(v, "source")?)?,
        "due_sources" => json!(store.due_source_checks(text(v, "now")?, id(v, "limit")?)?),
        "check_success" => {
            store.source_check_success(
                id(v, "source")?,
                id(v, "book")?,
                id(v, "toc")?,
                text(v, "hash")?,
                id(v, "new")?,
                text(v, "checked")?,
                text(v, "next")?,
            )?;
            Value::Null
        }
        "check_failure" => {
            store.source_check_failure(
                id(v, "source")?,
                text(v, "error")?,
                text(v, "checked")?,
                text(v, "next")?,
                id(v, "count")?,
            )?;
            Value::Null
        }
        "import_snapshots" => store.import_source_snapshots(
            id(v, "source")?,
            v["items"].as_array().ok_or("missing items")?,
        )?,
        "auto_state" => store.automation_state(id(v, "project")?)?,
        "auto_cursor" => {
            store.automation_cursor(id(v, "project")?, id(v, "index")?, id(v, "rulate")?)?;
            Value::Null
        }
        "auto_create" => {
            json!(store.create_automation_run(v["plan"].as_array().ok_or("missing plan")?)?)
        }
        "auto_run" => store.automation_run(id(v, "run")?)?,
        "auto_active" => store.active_automation_run()?,
        "auto_runs" => json!(store.automation_runs(id(v, "limit")?)?),
        "auto_status" => store.automation_status(id(v, "run")?)?,
        "auto_update" => {
            store.update_automation_run(id(v, "run")?, &v["patch"])?;
            Value::Null
        }
        "auto_finish" => {
            store.finish_automation_run(id(v, "run")?, flag(v, "cancelled")?)?;
            Value::Null
        }
        "auto_event" => json!(store.append_automation_event(
            id(v, "run")?,
            id(v, "project")?,
            text(v, "stage")?,
            id(v, "index")?,
            text(v, "level")?,
            text(v, "message")?
        )?),
        "auto_events" => {
            json!(store.automation_events(id(v, "run")?, v["after"].as_i64(), id(v, "limit")?)?)
        }
        _ => return Err("unknown operation".into()),
    })
}
fn main() -> Result<()> {
    let path = PathBuf::from(env::args_os().nth(1).ok_or("missing database path")?);
    if std::fs::read(
        path.parent()
            .ok_or("missing parent")?
            .join(".fuul-test-profile"),
    )? != b"disposable\n"
    {
        return Err("disposable profile required".into());
    }
    let mut store = ProjectStore::open_existing(&path)?;
    for line in io::stdin().lock().lines() {
        let value: Value = serde_json::from_str(&line?)?;
        let answer = match execute(&mut store, &value) {
            Ok(v) => json!({"ok":true,"value":v}),
            Err(e) => json!({"ok":false,"error":e.to_string()}),
        };
        println!("{}", serde_json::to_string(&answer)?);
    }
    Ok(())
}
