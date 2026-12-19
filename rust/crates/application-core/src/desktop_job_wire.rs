//! Ordered bounded acknowledgements for explicitly admitted disposable jobs.
//! EOF is a cooperative cancellation, never permission to commit.
use std::io::{self, BufRead, Read, Write};

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

pub fn emit(value: &serde_json::Value) -> Result<()> {
    let mut output = io::stdout().lock();
    writeln!(output, "{}", serde_json::to_string(value)?)?;
    output.flush()?;
    Ok(())
}

pub fn acknowledge(stage: &str, done: usize, total: usize) -> std::result::Result<bool, String> {
    emit(&serde_json::json!({"event":stage,"done":done,"total":total}))
        .map_err(|error| error.to_string())?;
    let mut bytes = Vec::new();
    io::stdin()
        .lock()
        .take(32)
        .read_until(b'\n', &mut bytes)
        .map_err(|error| error.to_string())?;
    match bytes.as_slice() {
        b"continue\n" | b"continue\r\n" => Ok(true),
        b"cancel\n" | b"cancel\r\n" | b"" => Ok(false),
        _ => Err("invalid collection owner acknowledgement".into()),
    }
}
