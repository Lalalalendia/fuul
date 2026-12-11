//! Minimal semicolon CSV writer; neutralize executable spreadsheet formulas.
use crate::Result;
use std::io::Write;

fn cell(raw: &str) -> String {
    let mut value = raw.to_owned();
    if raw.starts_with(['\t', '\r', '\n']) || raw.trim_start().starts_with(['=', '+', '-', '@']) {
        value.insert(0, '\'');
    }
    if value.contains([';', '"', '\r', '\n']) {
        format!("\"{}\"", value.replace('"', "\"\""))
    } else {
        value
    }
}

pub(super) fn row<'a>(
    out: &mut impl Write,
    values: impl IntoIterator<Item = &'a str>,
) -> Result<()> {
    let line = values.into_iter().map(cell).collect::<Vec<_>>().join(";");
    out.write_all(line.as_bytes())?;
    out.write_all(b"\r\n")?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn quoting_and_formula_neutralization_preserve_plain_metadata() {
        let mut out = Vec::new();
        row(
            &mut out,
            ["Книга", "a;b", "quote \"x\"", "line\nnext", "=1+1"],
        )
        .unwrap();
        assert_eq!(
            String::from_utf8(out).unwrap(),
            "Книга;\"a;b\";\"quote \"\"x\"\"\";\"line\nnext\";'=1+1\r\n"
        );
    }
}
