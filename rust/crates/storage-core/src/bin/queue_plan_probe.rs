//! Offline probe for original EPUB identity and initial queue planning.
use fuul_storage_core::{
    queue::{epub_signature, Queue},
    Result,
};
use serde_json::{json, Value};
use std::path::Path;

fn main() -> Result<()> {
    let input: Value = serde_json::from_str(&std::io::read_to_string(std::io::stdin())?)?;
    let epub = Path::new(input["epub"].as_str().ok_or("missing EPUB path")?);
    let output = Path::new(input["output"].as_str().ok_or("missing output path")?);
    let tasks = input["tasks"]
        .as_array()
        .ok_or("missing tasks")?
        .iter()
        .enumerate()
        .map(|(index, payload)| (format!("task-{index}"), payload.clone()))
        .collect::<Vec<_>>();
    let queue = Queue::new()?;
    let report = queue.replace_initial(&tasks, &input["history"], 100.0)?;
    queue.save_for_epub(output, epub)?;
    println!(
        "{}",
        json!({"signature":epub_signature(epub)?,"inserted":report.inserted,
            "dropped_chapters":report.dropped_chapters,"revision":queue.revision()})
    );
    Ok(())
}
