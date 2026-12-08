//! Byte-level original-response oracle. Synthetic fixtures only.
use fuul_provider_core::{nonstream_response, response::End, stream_response::Decoder, Result};
use serde_json::{json, Value};
use std::io::{self, BufRead};

fn bytes(v: &Value) -> Result<Vec<u8>> {
    v.as_array()
        .ok_or("missing byte array")?
        .iter()
        .map(|n| {
            let n = n.as_u64().ok_or("invalid byte")?;
            Ok(u8::try_from(n)?)
        })
        .collect()
}

fn run(v: &Value) -> Result<Value> {
    let end = match v["end"].as_str() {
        Some("stall") => End::Stalled,
        Some("network") => End::NetworkError,
        _ => End::Eof,
    };
    let chunks = v["chunks"].as_array().ok_or("missing chunks")?;
    if v["stream"].as_bool().unwrap_or(false) {
        let mut decoder = Decoder::new(v["model"].as_str().unwrap_or("model"));
        for chunk in chunks {
            if !decoder.push(&bytes(chunk)?) {
                break;
            }
        }
        let progress = decoder.progress();
        return Ok(json!({"outcome":decoder.finish(end).data(),"progress":progress}));
    }
    let mut body = Vec::new();
    for chunk in chunks {
        body.extend(bytes(chunk)?);
    }
    let length = v["content_length"].as_u64().map(|n| n as usize);
    Ok(json!({"outcome":nonstream_response::decode(&body,end,length).data(),"progress":null}))
}

fn main() -> Result<()> {
    for line in io::stdin().lock().lines() {
        let v: Value = serde_json::from_str(&line?)?;
        let result = match run(&v) {
            Ok(data) => json!({"ok":true,"data":data}),
            Err(err) => json!({"ok":false,"error":err.to_string()}),
        };
        println!("{result}");
    }
    Ok(())
}
