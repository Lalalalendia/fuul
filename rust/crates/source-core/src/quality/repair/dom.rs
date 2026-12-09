//! Plan replacements against one immutable target DOM. No global fuzzy match,
//! no markup injection and no edits to an unrequested visible text node.
use super::protocol::plain;
use crate::{
    book_text::{trim, Result},
    chapter_context::{field, truthy},
    html_dom::{Fragment, Kind},
    html_slots::{visible_slots, DomSlot},
};
use serde_json::{json, Value};
use std::collections::{BTreeMap, HashMap};

#[derive(PartialEq, Eq)]
struct Signature {
    fragment: String,
    text: String,
    path: String,
}

fn signatures(provenance: &[Value]) -> Result<HashMap<String, Signature>> {
    let mut by_slot = HashMap::new();
    for item in provenance {
        let slot = field(item, "target_slot_id");
        let fragment = if truthy(&item["target_fragment_id"]) {
            field(item, "target_fragment_id")
        } else {
            slot.clone()
        };
        let sig = Signature {
            fragment,
            text: field(item, "translated_text"),
            path: field(item, "target_dom_path"),
        };
        if slot.is_empty() || by_slot.get(&slot).is_some_and(|prior| prior != &sig) {
            return Err("contradictory stable provenance slot".into());
        }
        by_slot.insert(slot, sig);
    }
    Ok(by_slot)
}

fn resolved_path<'a>(slots: &'a [DomSlot], path: &str) -> Option<&'a DomSlot> {
    let wanted = path.trim_matches('/');
    if wanted.is_empty() {
        return None;
    }
    slots.iter().find(|slot| {
        let prefix = slot.path.rsplit_once("/text()[").map_or("", |(p, _)| p);
        let visible = format!("{prefix}/text()[{}]", slot.ordinal);
        let absolute = visible.trim_matches('/');
        let relative = absolute.split_once('/').map_or(absolute, |(_, tail)| tail);
        wanted == absolute || wanted == relative
    })
}

struct Edit {
    start: usize,
    end: usize,
    replacement: String,
}

fn path_edit(slot: &DomSlot, current: &str, replacement: &str) -> Result<Edit> {
    if trim(&slot.text) != trim(current) {
        return Err("stable provenance DOM path no longer confirms target".into());
    }
    let (start, end) = slot
        .text
        .find(current)
        .map_or((0, slot.text.len()), |i| (i, i + current.len()));
    Ok(Edit {
        start,
        end,
        replacement: replacement.to_owned(),
    })
}

fn unique_edit(slots: &[DomSlot], current: &str, replacement: &str) -> Result<(usize, Edit)> {
    if current.is_empty() {
        return Err("empty provenance text".into());
    }
    let mut matches = slots.iter().enumerate().flat_map(|(index, slot)| {
        slot.text
            .match_indices(current)
            .map(move |(start, _)| (index, start))
    });
    let (index, start) = matches.next().ok_or("stable target text absent")?;
    if matches.next().is_some() {
        return Err("stable target cannot be located uniquely".into());
    }
    Ok((
        index,
        Edit {
            start,
            end: start + current.len(),
            replacement: replacement.to_owned(),
        },
    ))
}

fn locate(
    slots: &[DomSlot],
    stable: &HashMap<String, Signature>,
    id: &str,
    text: &str,
) -> Result<(usize, Edit)> {
    if stable.is_empty() {
        let index = id.strip_prefix("TGT_").unwrap_or(id).parse::<usize>()?;
        let slot = slots.get(index).ok_or("target index outside scope")?;
        return Ok((
            index,
            Edit {
                start: 0,
                end: slot.text.len(),
                replacement: text.to_owned(),
            },
        ));
    }
    let sig = stable
        .get(id)
        .ok_or("target slot absent in stable provenance")?;
    if let Some(slot) = resolved_path(slots, &sig.path) {
        let index = slots
            .iter()
            .position(|v| v.id == slot.id)
            .expect("known DOM slot");
        Ok((index, path_edit(slot, &sig.text, text)?))
    } else {
        unique_edit(slots, &sig.text, text)
    }
}

fn apply_edits(text: &str, edits: &mut [Edit]) -> Result<String> {
    edits.sort_by_key(|e| (e.start, e.end));
    let mut result = String::new();
    let mut cursor = 0;
    for edit in edits {
        if edit.start < cursor || edit.end <= edit.start {
            return Err("overlapping or empty targeted edit".into());
        }
        result.push_str(text.get(cursor..edit.start).ok_or("invalid edit start")?);
        result.push_str(&edit.replacement);
        cursor = edit.end;
    }
    result.push_str(text.get(cursor..).ok_or("invalid edit end")?);
    Ok(result)
}

pub fn apply_replacements(
    html: &str,
    replacements: &Value,
    provenance: &[Value],
) -> Result<String> {
    let replacements = replacements.as_object().ok_or("expected replacement map")?;
    if replacements.is_empty() {
        return Ok(html.to_owned());
    }
    let stable = signatures(provenance)?;
    let mut dom = Fragment::new(html);
    let slots = visible_slots(&dom, dom.root());
    let mut edits = BTreeMap::<usize, Vec<Edit>>::new();
    for (id, value) in replacements {
        let text = plain(value)?;
        let (index, edit) = locate(&slots, &stable, id, text)?;
        edits.entry(index).or_default().push(edit);
    }
    let mut expected = slots
        .iter()
        .map(|slot| slot.text.clone())
        .collect::<Vec<_>>();
    for (index, mut edits) in edits {
        let text = apply_edits(&slots[index].text, &mut edits)?;
        if !matches!(dom.nodes[slots[index].id].kind, Kind::Text(_)) {
            return Err("target is not a visible text node".into());
        }
        dom.nodes[slots[index].id].kind = Kind::Text(text.clone());
        expected[index] = text;
    }
    let output = dom.html();
    let after = Fragment::new(&output);
    let actual = visible_slots(&after, after.root());
    if !expected
        .iter()
        .map(String::as_str)
        .eq(actual.iter().map(|s| s.text.as_str()))
    {
        return Err("target repair changed visible text outside requested scope".into());
    }
    Ok(output)
}

pub fn updated_provenance(provenance: &[Value], replacements: &Value) -> Vec<Value> {
    provenance
        .iter()
        .cloned()
        .map(|mut item| {
            let slot = field(&item, "target_slot_id");
            if let Some(replacement) = replacements.get(&slot) {
                item["translated_text"] = replacement.clone();
                item["origin"] = json!("targeted_repair");
            } else if item.get("origin").is_none() {
                item["origin"] = json!("translation");
            }
            item
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use super::apply_replacements;
    use serde_json::json;

    #[test]
    fn exact_path_distinguishes_repeated_text_and_rejects_stale_path() {
        let html = "<body><p>Да.</p><p>Да.</p></body>";
        let provenance = [
            json!({"target_slot_id":"S","translated_text":"Да.","target_dom_path":"/body/p[1]/text()[0]"}),
        ];
        let repaired = apply_replacements(html, &json!({"S":"Нет."}), &provenance).unwrap();
        assert_eq!(repaired, "<body><p>Да.</p><p>Нет.</p></body>");
        let stale = [
            json!({"target_slot_id":"S","translated_text":"Нет.","target_dom_path":"/body/p[1]/text()[0]"}),
        ];
        assert!(apply_replacements(html, &json!({"S":"Да."}), &stale).is_err());
    }

    #[test]
    fn disjoint_substrings_share_one_node_without_order_dependence() {
        let html = "<body><p>Первый второй.</p></body>";
        let provenance = [
            json!({"target_slot_id":"A","translated_text":"Первый"}),
            json!({"target_slot_id":"B","translated_text":"второй"}),
        ];
        let repaired =
            apply_replacements(html, &json!({"A":"Новый","B":"третий"}), &provenance).unwrap();
        assert_eq!(repaired, "<body><p>Новый третий.</p></body>");
        let overlap = [
            json!({"target_slot_id":"A","translated_text":"Первый второй"}),
            json!({"target_slot_id":"B","translated_text":"второй"}),
        ];
        assert!(apply_replacements(html, &json!({"A":"Новый","B":"третий"}), &overlap).is_err());
    }
}
