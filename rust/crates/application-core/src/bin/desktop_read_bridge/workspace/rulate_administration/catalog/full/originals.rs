//! Refresh supported originals through the restricted public reader only.
use fuul_application_core::{
    public_source_collection::{Book, Reader},
    rulate_publishing::PublishClock,
};
use fuul_storage_core::{
    project_store::{workspace_exchange::Scope, ProjectStore},
    Result,
};
use serde_json::{json, Value};
use std::collections::BTreeSet;

#[derive(Default)]
pub(super) struct Totals {
    updated: usize,
    added: u64,
    unsupported: usize,
    external: usize,
    no_source: usize,
}

impl Totals {
    pub(super) fn receipt(&self) -> Value {
        json!({"updated":self.updated,"added_chapters":self.added,
            "unsupported":self.unsupported,"external":self.external,"no_source":self.no_source})
    }
}

fn domain(book: &Book) -> &'static str {
    match book.layout() {
        "69shuba" => "69shuba.com",
        "101kanshu" => "101kanshu.com",
        _ => "101kks.com",
    }
}

fn read_toc(book: Book, clock: &mut impl PublishClock) -> Result<Vec<Value>> {
    if !clock.wait(1.5) || clock.stopped() {
        return Err("source catalog cancelled".into());
    }
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()?;
    let mut reader = Reader::new(book)?;
    let toc = runtime.block_on(reader.toc())?;
    if clock.stopped() {
        return Err("source catalog cancelled before persistence".into());
    }
    Ok(toc)
}

pub(super) fn sync_project(
    store: &mut ProjectStore,
    clock: &mut impl PublishClock,
    owner: (i64, i64),
    project: i64,
    totals: &mut Totals,
) -> Result<()> {
    let scope = store.sync_scope(project, owner.0)?;
    if scope.site_user != owner.1 {
        return Err("source project account changed".into());
    }
    let sources = store.list_sources(project)?;
    if sources.is_empty() {
        totals.no_source += 1;
    }
    let mut seen = BTreeSet::new();
    for row in sources {
        if clock.stopped() {
            return Err("source catalog cancelled".into());
        }
        let url = row["source_url"].as_str().unwrap_or("");
        let source_domain = row["domain"].as_str().unwrap_or("");
        let Ok(book) = Book::parse(source_domain, url) else {
            totals.unsupported += 1;
            continue;
        };
        if !seen.insert((book.layout(), book.id().to_owned())) {
            continue;
        }
        if row["catalog_kind"].as_str().is_some_and(|s| !s.is_empty()) {
            totals.external += 1;
            continue;
        }
        let result = if row["discovered_only"] == 1 {
            let toc = read_toc(book.clone(), clock)?;
            store.save_discovered_public_toc(&scope, url, (domain(&book), book.id()), &toc)?
        } else {
            let source = row["id"]
                .as_i64()
                .filter(|id| *id > 0)
                .ok_or("invalid source ID")?;
            let scope = Scope {
                account: owner.0,
                project,
                source,
            };
            let before = store.public_source_snapshot(scope)?;
            let toc = read_toc(book, clock)?;
            store.save_public_toc(scope, &before, &toc)?
        };
        totals.updated += 1;
        totals.added += result["added"].as_u64().ok_or("missing source receipt")?;
    }
    Ok(())
}
