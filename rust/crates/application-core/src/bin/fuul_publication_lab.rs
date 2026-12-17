//! Scoped local publication preparation and isolated recorded acceptance.
#[path = "fuul_publication_lab/boosty_plan.rs"]
mod boosty_plan;
#[path = "fuul_publication_lab/boosty_recorded.rs"]
mod boosty_recorded;
#[path = "fuul_publication_lab/cli.rs"]
mod cli;
#[path = "fuul_publication_lab/manual_export.rs"]
mod manual_export;
#[path = "fuul_publication_lab/recorded.rs"]
mod recorded;
#[path = "fuul_publication_lab/rulate_recorded.rs"]
mod rulate_recorded;

use cli::{arguments, now, read_request, scope, Request};
use fuul_application_core::desktop_job_wire::emit;
use fuul_storage_core::{
    project_store::publication_review::{boosty_catalog, preview},
    Result,
};
use serde_json::json;

fn main() -> Result<()> {
    let args = arguments()?;
    let value = match args.mode.as_str() {
        "--catalog" => {
            json!({"posts":boosty_catalog(&args.root.join("projects.sqlite3"),args.owner,args.project)?})
        }
        "--review" => {
            let request: Request = read_request()?;
            now(&request)?;
            scope(&args, &request)?;
            serde_json::to_value(preview(
                &args.root.join("projects.sqlite3"),
                &request.selection,
                &request.now,
            )?)?
        }
        "--boosty-plan-options" | "--boosty-plan-review" | "--boosty-plan-save" => {
            boosty_plan::run(&args)?
        }
        "--workspace-export" => manual_export::run(&args, read_request()?)?,
        "--events" => recorded::run(&args, read_request()?)?,
        "--erolate-recorded" => rulate_recorded::run_erolate(&args, read_request()?)?,
        _ => return Err("unsupported recorded publication mode".into()),
    };
    emit(&value)
}
