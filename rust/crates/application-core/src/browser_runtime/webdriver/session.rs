//! Typed W3C page, script and element commands.
use super::{Result, WebDriver};
use serde_json::{json, Value};

const ELEMENT: &str = "element-6066-11e4-a52e-4f735466cecf";

fn element_id(element: &Value) -> Result<&str> {
    let id = element[ELEMENT]
        .as_str()
        .ok_or("missing WebDriver element identity")?;
    if id.is_empty()
        || id.len() > 512
        || !id
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_' | b'.'))
    {
        return Err("invalid WebDriver element identity".into());
    }
    Ok(id)
}

impl WebDriver {
    pub fn navigate(&self, url: &str, timeout_ms: u64) -> Result<()> {
        if !(1..=60_000).contains(&timeout_ms) {
            return Err("invalid navigation timeout".into());
        }
        self.call(
            "POST",
            "/timeouts",
            Some(json!({"pageLoad":timeout_ms,"script":25_000,"implicit":0})),
        )?;
        self.call("POST", "/url", Some(json!({"url":url})))?;
        Ok(())
    }

    pub fn url(&self) -> Result<String> {
        self.call("GET", "/url", None)?
            .as_str()
            .map(str::to_owned)
            .ok_or("invalid WebDriver URL".into())
    }

    /// Count all open windows without reading their URLs or page contents.
    pub fn window_count(&self) -> Result<usize> {
        let value = self.call("GET", "/window/handles", None)?;
        let windows = value.as_array().ok_or("invalid WebDriver window list")?;
        if windows
            .iter()
            .any(|id| id.as_str().is_none_or(str::is_empty))
        {
            return Err("invalid WebDriver window identity".into());
        }
        Ok(windows.len())
    }

    pub fn script(&self, script: &str, args: Vec<Value>) -> Result<Value> {
        self.call(
            "POST",
            "/execute/sync",
            Some(json!({"script":script,"args":args})),
        )
    }

    pub fn click(&self, element: &Value) -> Result<()> {
        self.call(
            "POST",
            &format!("/element/{}/click", element_id(element)?),
            Some(json!({})),
        )?;
        Ok(())
    }

    pub fn fill(&self, element: &Value, text: &str) -> Result<()> {
        let id = element_id(element)?;
        self.call("POST", &format!("/element/{id}/clear"), Some(json!({})))?;
        self.call(
            "POST",
            &format!("/element/{id}/value"),
            Some(json!({"text":text})),
        )?;
        Ok(())
    }

    /// Chrome-only text insertion; handles supplementary Unicode without key synthesis.
    pub fn insert_text(&self, text: &str) -> Result<()> {
        self.call(
            "POST",
            "/goog/cdp/execute",
            Some(json!({"cmd":"Input.insertText","params":{"text":text}})),
        )?;
        Ok(())
    }

    pub fn clear(&self, element: &Value) -> Result<()> {
        self.call(
            "POST",
            &format!("/element/{}/clear", element_id(element)?),
            Some(json!({})),
        )?;
        Ok(())
    }

    /// W3C Enter key on the active element, not an arbitrary script event.
    pub fn press_enter(&self) -> Result<()> {
        self.active_key("\u{e007}")
    }

    pub fn press_escape(&self) -> Result<()> {
        self.active_key("\u{e00c}")
    }

    fn active_key(&self, key: &str) -> Result<()> {
        let element = self.call("GET", "/element/active", None)?;
        self.call(
            "POST",
            &format!("/element/{}/value", element_id(&element)?),
            Some(json!({"text":key})),
        )?;
        Ok(())
    }

    pub fn in_frame(&self, frame: &Value, script: &str, args: Vec<Value>) -> Result<Value> {
        element_id(frame)?;
        self.call("POST", "/frame", Some(json!({"id":frame})))?;
        let result = self.script(script, args);
        // Return to the top-level page even if the script was rejected.
        self.call("POST", "/frame", Some(json!({"id":null})))?;
        result
    }
}
