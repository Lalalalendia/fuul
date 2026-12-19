//! Local add-only estimate. A cached or absent row never authorizes a remote write.
use crate::Result;
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet, VecDeque};

const LIMIT: usize = 1_000;
const CAPACITY: usize = 8;
type Graph = BTreeMap<i64, BTreeSet<i64>>;

fn selected_rows(rows: &[Value], selected: Option<Vec<i64>>) -> Result<BTreeMap<i64, &Value>> {
    let all: BTreeMap<_, _> = rows
        .iter()
        .filter_map(|row| row["book_id"].as_i64().map(|id| (id, row)))
        .collect();
    let ids = selected.unwrap_or_else(|| all.keys().copied().collect());
    if ids.len() < 2 || ids.len() > LIMIT {
        return Err("select 2 to 1000 books for offline preview".into());
    }
    let mut books = BTreeMap::new();
    for id in ids {
        let row = all.get(&id).ok_or("selected book is outside account")?;
        if id <= 0 || books.insert(id, *row).is_some() {
            return Err("invalid or duplicate book selection".into());
        }
    }
    Ok(books)
}

fn ideal(ids: &[i64]) -> Graph {
    let n = ids.len();
    let mut degree = 6usize;
    while n > degree.pow(3) && degree < CAPACITY {
        degree += 1;
    }
    ids.iter()
        .enumerate()
        .map(|(i, &source)| {
            let mut targets = BTreeSet::new();
            for offset in 0..degree.min(n - 1) {
                let target = ids[(degree * i + offset) % n];
                if target != source {
                    targets.insert(target);
                }
            }
            for offset in degree..degree + n {
                if targets.len() >= degree.min(n - 1) {
                    break;
                }
                let target = ids[(degree * i + offset) % n];
                if target != source {
                    targets.insert(target);
                }
            }
            (source, targets)
        })
        .collect()
}

fn distance(graph: &Graph, start: i64) -> (usize, usize, usize) {
    let mut seen = BTreeMap::from([(start, 0usize)]);
    let mut queue = VecDeque::from([start]);
    let mut max = 0;
    let mut sum = 0;
    while let Some(node) = queue.pop_front() {
        let depth = seen[&node] + 1;
        for &target in &graph[&node] {
            if graph.contains_key(&target) && !seen.contains_key(&target) {
                seen.insert(target, depth);
                queue.push_back(target);
                sum += depth;
                max = max.max(depth);
            }
        }
    }
    (max, sum, graph.len() - seen.len())
}

fn metrics(graph: &Graph) -> Value {
    let mut diameter = 0;
    let mut distance_sum = 0;
    let mut unreachable = 0;
    for &source in graph.keys() {
        let (max, sum, missing) = distance(graph, source);
        diameter = diameter.max(max);
        distance_sum += sum;
        unreachable += missing;
    }
    let pairs = graph.len() * (graph.len() - 1) - unreachable;
    let mean = if pairs == 0 {
        0.0
    } else {
        distance_sum as f64 / pairs as f64
    };
    json!({"diameter":if unreachable==0{Some(diameter)}else{None},
        "mean_distance":(mean*1000.0).round()/1000.0,"unreachable":unreachable})
}

fn targets(row: &Value, ideal: &BTreeSet<i64>) -> Result<(BTreeSet<i64>, Vec<i64>, Option<usize>)> {
    let physical = row["observed"]
        .as_array()
        .map(|entries| {
            entries
                .iter()
                .map(|id| id.as_i64().ok_or("invalid observed ID"))
                .collect::<std::result::Result<Vec<_>, _>>()
        })
        .transpose()?;
    let occupied = physical.as_ref().map(Vec::len);
    let mut wanted: BTreeSet<_> = physical.unwrap_or_default().into_iter().collect();
    let mut add = Vec::new();
    for &target in ideal {
        if occupied.unwrap_or(0) + add.len() >= CAPACITY {
            break;
        }
        if wanted.insert(target) {
            add.push(target);
        }
    }
    Ok((wanted, add, occupied))
}

pub(super) fn preview(rows: &[Value], selected: Option<Vec<i64>>) -> Result<Value> {
    let books = selected_rows(rows, selected)?;
    let ids: Vec<_> = books.keys().copied().collect();
    let desired = ideal(&ids);
    let mut graph = Graph::new();
    let mut items = Vec::new();
    let mut additions = 0;
    let mut unknown = 0;
    for (&source, row) in &books {
        let (wanted, add, occupied) = targets(row, &desired[&source])?;
        additions += add.len();
        unknown += usize::from(occupied.is_none());
        items.push(json!({"book_id":source,"title":row["title"],"occupied":occupied,
            "proposed":add,"targets":wanted,"observed":row["observed"],"checked_at":row["checked_at"]}));
        graph.insert(source, wanted);
    }
    Ok(
        json!({"mode":"OFFLINE_ESTIMATE","books":items,"additions":additions,
        "unknown":unknown,"removals":0,"metrics":metrics(&graph),"remote_requests":0}),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn three_hop_network_for_three_hundred_books() {
        let rows: Vec<_> = (1..=300)
            .map(|id| json!({"book_id":id,"title":"Book","observed":null}))
            .collect();
        let plan = preview(&rows, None).unwrap();
        assert_eq!(plan["metrics"]["unreachable"], 0);
        assert!(plan["metrics"]["diameter"].as_u64().unwrap() <= 3);
        assert_eq!(plan["unknown"], 300);
        assert_eq!(plan["removals"], 0);
    }

    #[test]
    fn external_links_and_duplicate_rows_consume_capacity() {
        let rows = vec![
            json!({"book_id":1,"observed":[99,99,98,97,96,95,-2,-1]}),
            json!({"book_id":2,"observed":[]}),
        ];
        let result = preview(&rows, None).unwrap();
        assert_eq!(result["books"][0]["proposed"], json!([]));
        assert_eq!(result["books"][0]["occupied"], 8);
        assert_eq!(result["books"][1]["proposed"], json!([1]));
        assert_eq!(result["metrics"]["unreachable"], 1);
        assert!(preview(&rows, Some(vec![1, 3])).is_err());
    }
}
