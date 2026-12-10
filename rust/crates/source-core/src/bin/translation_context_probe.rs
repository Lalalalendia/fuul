use fuul_source_core::{
    book_text::Result, chapter_context as c, glossary_discovery as g, glossary_matcher::Matcher,
    translation_context as t,
};
use serde_json::{json, Value};
use std::io::{self, BufRead};
fn s<'a>(v: &'a Value, k: &str) -> &'a str {
    v[k].as_str().unwrap_or("")
}
fn a<'a>(v: &'a Value, k: &str) -> &'a [Value] {
    v[k].as_array().map(Vec::as_slice).unwrap_or(&[])
}
fn strings(v: &Value, k: &str) -> Vec<String> {
    a(v, k)
        .iter()
        .filter_map(Value::as_str)
        .map(str::to_owned)
        .collect()
}
fn object(v: &Value, k: &str) -> Result<g::OrderedObject> {
    if let Some(raw) = v[k].as_str() {
        g::parse_object(raw)
    } else {
        Ok(Vec::new())
    }
}
fn run(v: &Value) -> Result<Value> {
    let glossary = if v["glossary"].is_array() {
        t::from_list(a(v, "glossary"))
    } else {
        object(v, "glossary")?
    };
    let versions = object(v, "versions")?;
    let chapters = strings(v, "chapters");
    let nodes = strings(v, "nodes");
    let chapter = s(v, "chapter");
    let source_hash = s(v, "source_hash");
    let glossary_hash = s(v, "glossary_hash");
    let snapshot = &v["snapshot"];
    let predecessor = &v["predecessor"];
    Ok(match s(v, "op") {
        "session_ledger" => fuul_source_core::semantic_ledger::build(
            a(v, "rows"),
            &glossary,
            &chapters,
            v["minimum"].as_f64().unwrap_or(0.65),
            v["generated_at"].as_f64().unwrap_or(0.0),
        )?,
        "merge_session" => Value::Object(
            fuul_source_core::semantic_ledger::merge_session(&glossary, &v["ledger"])
                .into_iter()
                .collect(),
        ),
        "promote_session" => json!(fuul_source_core::semantic_ledger::promote(
            a(v, "glossary"),
            &v["ledger"],
            v["limit"].as_u64().unwrap_or(0) as usize
        )),
        "context_documents" => {
            let chapters: Vec<(String, String)> = serde_json::from_value(v["sources"].clone())?;
            json!(fuul_source_core::chapter_context_wire::documents(
                &chapters,
                predecessor
            )?)
        }
        "context_prompt" => json!(fuul_source_core::chapter_context_wire::build_prompt(
            a(v, "documents"),
            s(v, "glossary_text"),
            &v["anchor"]
        )?),
        "context_anchor" => fuul_source_core::chapter_context_wire::predecessor_anchor(
            a(v, "documents"),
            a(v, "pending"),
            &v["anchor"],
        ),
        "semantic_terms" => json!(fuul_source_core::chapter_context_wire::normalize_terms(
            &v["terms"],
            s(v, "text")
        )),
        "context_response" => json!(fuul_source_core::chapter_context_wire::validate_response(
            &v["payload"],
            a(v, "documents")
        )?),
        "context_decode" => json!(fuul_source_core::chapter_context_wire::decode_response(
            s(v, "raw"),
            v["partial"].as_bool().unwrap_or(false),
            v["network"].as_bool().unwrap_or(false)
        )?),
        "spans" => {
            let m = Matcher::new(strings(v, "keys"));
            let mut result = m
                .spans(&nodes)
                .into_iter()
                .map(|x| (x.node, x.start, x.end, x.original))
                .collect::<Vec<_>>();
            result.sort();
            json!(result)
        }
        "version" => {
            let result = t::apply_versioning(&glossary, &versions, &chapters, s(v, "folder"))?;
            Value::Object(result.into_iter().collect())
        }
        "glossary_hash" => json!(if v["glossary"].is_array() {
            c::glossary_list_fingerprint(a(v, "glossary"))
        } else {
            c::glossary_fingerprint(&glossary)
        }),
        "batches" => json!(c::batches(
            &chapters,
            &v["sizes"],
            v["limit"].as_i64().unwrap_or(0),
            &strings(v, "ordered")
        )),
        "tail" => json!(c::bounded_tail(
            s(v, "text"),
            v["limit"].as_i64().unwrap_or(0)
        )),
        "normalize" => c::normalize_model(&v["context"])?,
        "snapshot" => c::make_snapshot(
            chapter,
            source_hash,
            glossary_hash,
            &v["context"],
            predecessor,
            a(v, "semantic_terms"),
            v["generated_at"].as_f64().unwrap_or(0.0),
        )?,
        "current" => json!([
            c::policy_current(snapshot, glossary_hash),
            c::current(snapshot, source_hash, glossary_hash, predecessor)
        ]),
        "model" => c::model_facing(snapshot).unwrap_or(Value::Null),
        "conflicts" => {
            let result = c::conflicts(&v["context"], &glossary, chapter);
            json!([result, c::conflict_fingerprint(&json!(result))])
        }
        "compile" => {
            let scope = t::Scope {
                glossary: &glossary,
                versions: &versions,
                folder: s(v, "folder"),
                authority: &v["authority"],
                snapshots: &v["snapshots"],
                chapter_context_enabled: v["enabled"].as_bool().unwrap_or(false),
                chapters: &chapters,
                nodes: &nodes,
                advisory_limit: v["advisory_limit"].as_i64().unwrap_or(24),
            };
            let cache = v["cached_keys"]
                .as_array()
                .map(|_| Matcher::new(strings(v, "cached_keys")));
            let result = t::compile(&scope, cache.as_ref())?;
            let formatted = t::format(&result)?;
            json!([result, formatted])
        }
        _ => return Err("unknown operation".into()),
    })
}
fn main() {
    for line in io::stdin().lock().lines() {
        let result = line
            .map_err(|e| e.into())
            .and_then(|l| serde_json::from_str::<Value>(&l).map_err(|e| e.into()))
            .and_then(|v| run(&v));
        println!(
            "{}",
            match result {
                Ok(data) => json!({"ok":true,"data":data}),
                Err(err) => json!({"ok":false,"error":err.to_string()}),
            }
        );
    }
}
