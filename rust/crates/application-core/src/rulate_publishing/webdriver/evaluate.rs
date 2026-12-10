//! Execute only caller-owned constant scripts; data goes through JSON arguments.
use super::{Result, RulateBrowser};
use serde_json::{json, Value};

impl RulateBrowser<'_> {
    pub(super) fn evaluate(
        &self,
        script: &'static str,
        argument: Value,
        frame: Option<&str>,
    ) -> Result<Value> {
        self.origin()?;
        if let Some(selector) = frame {
            let frame = self.required(&[selector], true, 25_000)?;
            let script = format!("return ({script})(document.body,arguments[0]);");
            return self.page.in_frame(&frame, &script, vec![argument]);
        }
        let script = format!("return ({script})(arguments[0]);");
        self.page.script(&script, vec![argument])
    }

    pub(super) fn wait_script(
        &self,
        script: &'static str,
        argument: Value,
        timeout: u64,
    ) -> Result<Value> {
        let result = self.poll(timeout, || {
            let value = self.evaluate(script, argument.clone(), None)?;
            match value.as_bool() {
                Some(true) => Ok(Some(true)),
                Some(false) => Ok(None),
                None => Err("invalid browser wait predicate".into()),
            }
        })?;
        Ok(json!(result.is_some()))
    }
}
