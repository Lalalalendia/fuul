//! Exact access controls. Never click an arbitrary page text match.
use super::{poll, BoostyForm};
use crate::boosty_publishing::page::{Access, BrowserResult};
use serde_json::{json, Value};
use std::time::Duration;

const ACCESS: &str = r#"[data-test-id="ACCESSLEVELS:root"]"#;
const RADIO: &str = r#"
const root=arguments[0], wanted=arguments[1], read=arguments[2];
const visible=e=>{const r=e.getBoundingClientRect();return r.width>0&&r.height>0&&getComputedStyle(e).visibility==='visible';};
const label=e=>{
  const labels=[...(e.labels||[])].map(n=>n.innerText).join(' ');
  const ids=(e.getAttribute('aria-labelledby')||'').split(/\s+/).filter(Boolean);
  return (e.getAttribute('aria-label')||ids.map(id=>document.getElementById(id)?.innerText||'').join(' ')||labels||e.innerText||'').trim();
};
const nodes=[...root.querySelectorAll('input[type=radio],[role=radio]')];
const selected=nodes.filter(e=>e.checked===true||e.getAttribute('aria-checked')==='true');
if(read) return selected.length===1 ? label(selected[0]) : null;
const hits=nodes.filter(e=>label(e)===wanted);
if(hits.length!==1) return null;
const e=hits[0];
if(visible(e)) return e;
const labels=[...(e.labels||[])].filter(visible);
return labels.length===1 ? labels[0] : null;
"#;

fn label(access: Access) -> &'static str {
    match access {
        Access::Public => "Открыт для всех",
        Access::Subscribers => "Только подписчики",
    }
}

fn access_from_label(label: &str) -> BrowserResult<Access> {
    match label {
        "Открыт для всех" => Ok(Access::Public),
        "Только подписчики" => Ok(Access::Subscribers),
        _ => Err("Boosty access mode not confirmed".into()),
    }
}

impl BoostyForm<'_> {
    pub fn read_access(&self) -> BrowserResult<Access> {
        let root = self.required(ACCESS)?;
        let value = self.script(RADIO, vec![root, Value::Null, json!(true)])?;
        access_from_label(value.as_str().ok_or("Boosty radio state unavailable")?)
    }

    pub fn set_access(&self, access: Access) -> BrowserResult<()> {
        if self.read_access().ok() == Some(access) {
            return Ok(());
        }
        let root = self.required(ACCESS)?;
        let element = self.script(RADIO, vec![root, json!(label(access)), json!(false)])?;
        if element.is_null() {
            return Err("missing or ambiguous Boosty access option".into());
        }
        self.scope()?;
        self.page.click(&element)?;
        poll(Duration::from_secs(3), || {
            Ok(self.read_access().ok() == Some(access))
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn supported_access_labels_are_exact() {
        for access in [Access::Public, Access::Subscribers] {
            assert_eq!(access_from_label(label(access)).unwrap(), access);
        }
        assert!(access_from_label("Подписчики или разовая оплата").is_err());
        assert!(access_from_label("Только подписчики и другие").is_err());
    }
}
