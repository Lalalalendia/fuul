use super::{build, by_ratio, by_units, merge, pending, ready, record, restore, PlanInput};
use crate::{chapter_pipeline, source_snapshot::provider_bundle, translation_coverage};
use serde_json::{json, Value};

const HTML: &str =
    "<body><div><p>第一段。</p><p>第二段。</p><p>第三段。</p><p>第四段。</p></div></body>";

fn ids(html: &str) -> Vec<Value> {
    provider_bundle(html)
        .1
        .iter()
        .enumerate()
        .map(|(i, _)| json!(format!("doc:{i:06}")))
        .collect()
}

fn input<'a>(source: &'a str, ids: &'a [Value]) -> PlanInput<'a> {
    PlanInput {
        source,
        chapter: "chapter.xhtml",
        document: "doc",
        log_prefix: "chapter",
        ids,
        offset: 0,
        soft_target: 2,
    }
}

fn coverage(node: &Value) -> Value {
    let source = node["source_html"].as_str().unwrap();
    let job = node["job_id"].as_str().unwrap();
    let prepared = chapter_pipeline::prepare(source, "chapter.xhtml", job).unwrap();
    let atoms = prepared["atoms"].as_array().unwrap();
    let rows = atoms
        .iter()
        .enumerate()
        .map(|(i, atom)| {
            json!({"job_id":job,"covers":[atom["atom_id"]],
        "translation":format!("Переведённый фрагмент {i}.")})
        })
        .collect::<Vec<_>>();
    let c =
        translation_coverage::reconcile(&serde_json::to_string(&rows).unwrap(), atoms, job, true)
            .unwrap();
    translation_coverage::checkpoint(&c)
}

#[test]
fn nested_container_split_and_merge() {
    let split = by_units(HTML, 2).unwrap().unwrap();
    assert_eq!(split.merge_path, vec![0]);
    assert_eq!(
        merge(&split.left, &split.right, &split.merge_path).unwrap(),
        HTML
    );
    assert_eq!(by_ratio(HTML, 0.5).unwrap(), Some(split));
    assert!(merge("<body><p>А</p></body>", "<body><div>Б</div></body>", &[0]).is_err());
}

#[test]
fn paid_leaf_checkpoint_reopens_and_assembles_only_complete_set() {
    let ids = ids(HTML);
    let input = input(HTML, &ids);
    let initial = build(input).unwrap();
    let leaves = pending(input, &initial).unwrap();
    assert_eq!(leaves.len(), 2);
    let first = &leaves[0];
    let second = &leaves[1];
    let a = coverage(first);
    let b = coverage(second);
    let saved = record(input, &initial, first["job_id"].as_str().unwrap(), &a).unwrap();
    let disk: Value = serde_json::from_str(&serde_json::to_string(&saved).unwrap()).unwrap();
    assert_eq!(restore(input, &disk).unwrap(), saved);
    assert_eq!(pending(input, &disk).unwrap(), vec![second.clone()]);
    assert!(ready(input, &disk).unwrap().is_none());
    assert!(record(input, &disk, first["job_id"].as_str().unwrap(), &a).is_err());
    assert!(record(input, &disk, second["job_id"].as_str().unwrap(), &a).is_err());
    let done = record(input, &disk, second["job_id"].as_str().unwrap(), &b).unwrap();
    let result = ready(input, &done).unwrap().unwrap();
    assert_eq!(result["provenance"].as_array().unwrap().len(), 4);
    assert_eq!(result["html"].as_str().unwrap().matches("<p>").count(), 4);
    assert!(pending(input, &done).unwrap().is_empty());
    let mut corrupt = done.clone();
    corrupt["tree"]["left"]["translated_html"] = json!("<body>tampered</body>");
    assert!(restore(input, &corrupt).is_err());
    let changed = HTML.replace("第一段", "不同内容");
    assert!(restore(
        super::PlanInput {
            source: &changed,
            ..input
        },
        &done
    )
    .is_err());
}

#[test]
fn cloned_header_cannot_duplicate_source_units() {
    let html = "<html><head><title>标题</title></head><body><p>第一段</p><p>第二段</p><p>第三段</p></body></html>";
    let ids = ids(html);
    assert!(build(input(html, &ids)).is_err());
}
