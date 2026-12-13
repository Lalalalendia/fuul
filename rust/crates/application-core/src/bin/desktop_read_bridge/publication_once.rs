//! One-shot read-only Rulate review; no writer or browser is opened.
use fuul_storage_core::project_store::publication_review::{
    preview, ReviewRequest, RulateReviewRequest,
};
use std::{
    ffi::OsString,
    io::{self, Read},
    path::PathBuf,
};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

fn number(arg: Option<OsString>) -> Result<i64> {
    let arg = arg.ok_or("missing review identity")?;
    let id = arg.to_str().ok_or("invalid review identity")?.parse()?;
    if id <= 0 {
        return Err("invalid review identity".into());
    }
    Ok(id)
}

pub(super) fn run() -> Result<()> {
    let mut args = std::env::args_os().skip(2);
    let db = PathBuf::from(args.next().ok_or("missing review database")?);
    let scope = (
        number(args.next())?,
        number(args.next())?,
        number(args.next())?,
    );
    if args.next().is_some() || !db.is_absolute() || !db.is_file() {
        return Err("invalid review database or arguments".into());
    }
    let mut bytes = Vec::new();
    io::stdin().take(65537).read_to_end(&mut bytes)?;
    if bytes.len() > 65536 {
        return Err("oversized publication review request".into());
    }
    let request: RulateReviewRequest = serde_json::from_slice(&bytes)?;
    if (request.account, request.project, request.source) != scope {
        return Err("publication review scope differs".into());
    }
    let result = preview(&db, &ReviewRequest::Rulate(request), "")?;
    println!("{}", serde_json::to_string(&result)?);
    Ok(())
}
