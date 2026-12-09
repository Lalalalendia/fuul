use crate::{
    book_text::Result,
    chapter_context::{field, list, string},
};
use serde_json::Value;
use std::collections::HashMap;

pub(super) struct Scope<'a> {
    pub(super) atoms: &'a [Value],
    pub(super) positions: HashMap<String, usize>,
    pub(super) segments: HashMap<String, &'a Value>,
}

impl<'a> Scope<'a> {
    pub(super) fn new(result: &'a Value) -> Result<Self> {
        let atoms = list(&result["coverage"]["atoms"]);
        let positions: HashMap<_, _> = atoms
            .iter()
            .enumerate()
            .map(|(i, atom)| (field(atom, "atom_id"), i))
            .collect();
        if positions.len() != atoms.len() || positions.contains_key("") {
            return Err("invalid primary atom scope".into());
        }
        let mut segments = HashMap::new();
        for segment in list(&result["coverage"]["segments"]) {
            for id in list(&segment["covers"]) {
                let id = string(id);
                if !positions.contains_key(&id) || segments.insert(id, segment).is_some() {
                    return Err("invalid saved primary coverage".into());
                }
            }
        }
        Ok(Self {
            atoms,
            positions,
            segments,
        })
    }

    pub(super) fn ids(&self, raw: &Value) -> Result<Vec<String>> {
        let ids = list(&raw["atom_ids"])
            .iter()
            .map(string)
            .collect::<Vec<_>>();
        let mut positions = Vec::new();
        for id in &ids {
            positions.push(
                *self
                    .positions
                    .get(id)
                    .ok_or("debt atom outside primary scope")?,
            );
        }
        if ids.is_empty()
            || positions
                .windows(2)
                .any(|pair| pair[0].checked_add(1) != Some(pair[1]))
        {
            return Err("non-contiguous debt scope requires original planner".into());
        }
        Ok(ids)
    }

    pub(super) fn values(&self, ids: &[String], field: &str) -> Vec<Value> {
        ids.iter()
            .map(|id| self.atoms[self.positions[id]][field].clone())
            .collect()
    }

    pub(super) fn window(&self, left: usize, right: usize) -> Vec<String> {
        self.atoms[left..=right]
            .iter()
            .map(|atom| field(atom, "atom_id"))
            .collect()
    }

    pub(super) fn fits(&self, ids: &[String]) -> bool {
        ids.len() <= 12
            && self
                .values(ids, "source_text")
                .iter()
                .map(|text| string(text).chars().count())
                .sum::<usize>()
                <= 2400
    }

    pub(super) fn target(&self, ids: &[String], separator: &str) -> String {
        let mut seen = std::collections::HashSet::new();
        ids.iter()
            .filter_map(|id| self.segments.get(id))
            .filter(|seg| seen.insert(strings_key(seg)))
            .map(|seg| field(seg, "translation"))
            .filter(|text| !text.trim().is_empty())
            .map(|text| {
                if separator.is_empty() {
                    text
                } else {
                    text.trim().to_owned()
                }
            })
            .collect::<Vec<_>>()
            .join(separator)
    }
}

fn strings_key(segment: &Value) -> (String, String, String) {
    (
        field(segment, "segment_id"),
        segment["covers"].to_string(),
        field(segment, "translation"),
    )
}
