//! Single-shot browser mutations with bounded read-only locator waits.
use super::{Result, RulateBrowser};
use serde_json::{json, Value};

impl RulateBrowser<'_> {
    pub(super) fn wait_control(&self, selector: &str, state: &str, timeout: u64) -> Result<Value> {
        let visible = match state {
            "visible" => true,
            "attached" => false,
            _ => return Err("unknown element wait state".into()),
        };
        self.required(&[selector], visible, timeout)?;
        Ok(Value::Null)
    }

    pub(super) fn click_control(
        &self,
        selectors: &[&str],
        javascript: bool,
        timeout: u64,
    ) -> Result<Value> {
        let element = self.required(selectors, true, timeout)?;
        self.origin()?;
        if javascript {
            self.page.script("const e=arguments[0]; e.scrollIntoView({block:'center',inline:'nearest'}); e.click(); return true;",
                vec![element])?;
        } else {
            self.page.click(&element)?;
        }
        Ok(Value::Null)
    }

    pub(super) fn fill(&self, selector: &str, text: &str) -> Result<Value> {
        let element = self.required(&[selector], true, 25_000)?;
        self.origin()?;
        self.page.fill(&element, text)?;
        if self
            .page
            .script("return arguments[0].value;", vec![element])?
            .as_str()
            != Some(text)
        {
            return Err("Rulate field fill not confirmed".into());
        }
        Ok(Value::Null)
    }

    pub(super) fn select(&self, selector: &str, value: &str) -> Result<Value> {
        let element = self.required(&[selector], true, 25_000)?;
        self.origin()?;
        let result = self.page.script(
            r#"
const e=arguments[0],v=arguments[1];
if(!Array.from(e.options||[]).some(o=>o.value===v)) return false;
e.value=v;
e.dispatchEvent(new Event('input',{bubbles:true}));
e.dispatchEvent(new Event('change',{bubbles:true}));
return e.value===v;
"#,
            vec![element, json!(value)],
        )?;
        if result != true {
            return Err("Rulate option not confirmed".into());
        }
        Ok(Value::Null)
    }

    pub(super) fn checked(&self, selector: &str, checked: bool, required: bool) -> Result<Value> {
        let Some(element) = self.find(&[selector], false)? else {
            return if required {
                Err("required Rulate checkbox missing".into())
            } else {
                Ok(Value::Null)
            };
        };
        self.origin()?;
        let result = self.page.script(
            r#"
const e=arguments[0],v=arguments[1];
if(e.type!=='checkbox'||e.disabled) return false;
if(e.checked!==v) e.click();
return e.checked===v;
"#,
            vec![element, json!(checked)],
        )?;
        if result != true {
            return Err("Rulate checkbox not confirmed".into());
        }
        Ok(Value::Null)
    }
}
