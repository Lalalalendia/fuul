//! Independent recorded fragment editor: only ordered ad controls create a
//! second fragment. Never use this adapter against a real site.
use serde_json::{json, Value};
use std::collections::BTreeMap;

type Reply = std::result::Result<Value, String>;

#[derive(Clone, Copy, Default, PartialEq, Eq)]
enum Stage {
    #[default]
    Idle,
    Add,
    Plus,
    Empty,
    Editor,
    Source,
    Filled,
}

#[derive(Default)]
pub(super) struct Fixture {
    stage: Stage,
    chapter: i64,
    html: String,
    saved: BTreeMap<i64, String>,
}

fn row(html: Value, add: i32, edit: i32, arrow: i32) -> Value {
    json!({"html":html,"add":add,"edit":edit,"arrow":arrow})
}

impl Fixture {
    pub(super) fn seed_notice(&mut self, chapter: i64, html: String) {
        self.saved.insert(chapter, html);
    }

    pub(super) fn saved(&self) -> &BTreeMap<i64, String> {
        &self.saved
    }

    pub(super) fn visible(&self, selector: &str) -> bool {
        selector == "input[name='offEditor']"
            || selector == "textarea.cke_source"
                && matches!(self.stage, Stage::Source | Stage::Filled)
    }

    fn rows(&self, id: i64, body: Option<&Value>) -> Reply {
        let body = body
            .filter(|v| v.is_string())
            .ok_or("missing chapter body")?;
        let mut rows = vec![row(body.clone(), 1, 1, 0)];
        if let Some(html) = self.saved.get(&id) {
            rows.push(row(json!(html), 1, 1, 0));
        } else if id == self.chapter && self.stage == Stage::Empty {
            rows.push(row(Value::Null, 0, 0, 1));
        }
        Ok(json!(rows))
    }

    fn click_row(&mut self, arg: &Value, id: i64, body: Option<&Value>) -> Reply {
        let rows = self.rows(id, body)?;
        let rows = rows.as_array().ok_or("invalid fragment list")?;
        let before = rows.iter().map(|r| &r["html"]).collect::<Vec<_>>();
        if arg["before"] != json!(before) {
            return Err("recorded fragment changed".into());
        }
        let index = arg["index"].as_u64().ok_or("missing fragment index")? as usize;
        let selector = arg["selector"].as_str().ok_or("missing row selector")?;
        self.stage = match (self.stage, selector, index) {
            (Stage::Idle, s, 0) if s.starts_with("a.add") && rows.len() == 1 => {
                self.chapter = id;
                Stage::Add
            }
            (Stage::Empty, s, 1) if s.contains("icon-arrow-right") && id == self.chapter => {
                Stage::Editor
            }
            (Stage::Idle, s, 1) if s.starts_with("a.edit") && self.saved.contains_key(&id) => {
                self.chapter = id;
                Stage::Editor
            }
            _ => return Err("wrong recorded fragment control".into()),
        };
        Ok(json!(true))
    }

    fn click(&mut self, arg: &Value, id: i64) -> Reply {
        if id != self.chapter {
            return Err("advertisement chapter changed".into());
        }
        let selector = arg["selector"].as_str().ok_or("missing editor selector")?;
        self.stage = match (self.stage, selector) {
            (Stage::Add, "a.xp") if arg["text"] == "" => Stage::Plus,
            (Stage::Plus, "button") if arg["text"] == "Сохранить" => Stage::Empty,
            (Stage::Editor, s) if s.contains("cke_button__source") => Stage::Source,
            (Stage::Filled, "#sendTranslate") => {
                self.saved.insert(id, std::mem::take(&mut self.html));
                Stage::Idle
            }
            _ => return Err("recorded editor action out of order".into()),
        };
        Ok(json!(true))
    }

    pub(super) fn evaluate(
        &mut self,
        script: &str,
        arg: &Value,
        id: i64,
        body: Option<&Value>,
    ) -> Option<Reply> {
        if script.contains("JSON.stringify(contents)") {
            Some(self.click_row(arg, id, body))
        } else if script.contains("const candidates=Array.from") {
            Some(self.click(arg, id))
        } else if script.contains("return rows.map(row=>") && script.contains("div.text") {
            Some(self.rows(id, body))
        } else if script.contains("field.value=html") && script.contains("textarea.cke_source") {
            Some(self.fill(arg, id))
        } else {
            None
        }
    }

    fn fill(&mut self, arg: &Value, id: i64) -> Reply {
        if self.stage != Stage::Source || self.chapter != id {
            return Err("recorded source editor not active".into());
        }
        self.html = arg.as_str().ok_or("missing advertisement body")?.to_owned();
        if self.html.is_empty() {
            return Err("empty advertisement".into());
        }
        self.stage = Stage::Filled;
        Ok(json!(true))
    }

    pub(super) fn wait(&self, script: &str, arg: &Value, id: i64) -> Option<bool> {
        if script.contains("rows.length===before+1") {
            Some(self.chapter == id && self.stage == Stage::Empty && arg == &json!(1))
        } else if script.contains("textarea.cke_source,#sendTranslate") {
            Some(self.chapter == id && self.stage == Stage::Idle && self.saved.contains_key(&id))
        } else {
            None
        }
    }
}
