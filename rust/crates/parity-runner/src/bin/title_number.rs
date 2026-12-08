//! Test-only raw UTF-8 title adapter.
use fuul_source_core::chapter_numbers::extract_chapter_number_smart;
use std::io::{self, BufRead};

fn decode_hex(s: &str) -> Result<String, Box<dyn std::error::Error>> {
    if !s.is_ascii() || s.len() % 2 != 0 {
        return Err("invalid wire hex".into());
    }
    let bytes = (0..s.len())
        .step_by(2)
        .map(|i| u8::from_str_radix(&s[i..i + 2], 16))
        .collect::<Result<Vec<_>, _>>()?;
    Ok(String::from_utf8(bytes)?)
}
fn main() -> Result<(), Box<dyn std::error::Error>> {
    for line in io::stdin().lock().lines() {
        let title = decode_hex(&line?)?;
        match extract_chapter_number_smart(&title) {
            Ok(Some(number)) => println!("{number}"),
            Ok(None) => println!("_"),
            Err(_) => println!("OVERFLOW"),
        }
    }
    Ok(())
}
