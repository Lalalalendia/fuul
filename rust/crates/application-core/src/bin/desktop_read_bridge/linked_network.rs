//! Read-only linked-network bridge. Bounded input; no browser commands.
use fuul_storage_core::{project_store::linked_network, Result};
use serde::Deserialize;
use std::{
    io::{self, BufRead, Read},
    path::PathBuf,
};

#[derive(Deserialize)]
#[serde(tag = "op", rename_all = "snake_case", deny_unknown_fields)]
enum Request {
    Scopes,
    Catalog {
        site: String,
        scope: i64,
    },
    Preview {
        site: String,
        scope: i64,
        selected: Option<Vec<i64>>,
    },
}

fn request() -> Result<Request> {
    let mut bytes = Vec::new();
    io::stdin()
        .lock()
        .take(262_145)
        .read_until(b'\n', &mut bytes)?;
    if bytes.len() > 262_144 || bytes.pop() != Some(b'\n') {
        return Err("invalid linked-network request".into());
    }
    Ok(serde_json::from_slice(&bytes)?)
}

pub(super) fn run() -> Result<()> {
    let mut args = std::env::args_os().skip(2);
    let db = PathBuf::from(args.next().ok_or("missing project database")?);
    if args.next().is_some()
        || !db.is_absolute()
        || !db.is_file()
        || db.file_name().and_then(|n| n.to_str()) != Some("projects.sqlite3")
    {
        return Err("existing absolute project database required".into());
    }
    let db = db.canonicalize()?;
    let result = match request()? {
        Request::Scopes => linked_network::scopes(&db)?,
        Request::Catalog { site, scope } => linked_network::catalog(&db, &site, scope)?,
        Request::Preview {
            site,
            scope,
            selected,
        } => linked_network::preview(&db, &site, scope, selected)?,
    };
    println!("{}", serde_json::to_string(&result)?);
    Ok(())
}
