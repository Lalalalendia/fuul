//! Exact existing marker and separate fragment boundaries; fail closed on unknown layouts.
use crate::rulate_publishing::browser::{self as b, Command, Result, RulatePage};
use fuul_source_core::advertising::{looks_like_ad, MARKER};
use fuul_storage_core::project_store::advertising::AdTask;
use serde_json::{json, Value};

const OBSERVE: &str = r#"() => {
    const root=document.querySelector('#Tr');
    if(!root || document.querySelector('div.chic-pages')) return null;
    const rows=Array.from(root.querySelectorAll('tr')).filter(row=>
        Array.from(row.querySelectorAll('div.text,div.tools,td.c,td.o')).some(el=>el.closest('tr')===row));
    return rows.map(row=>{
        const within=selector=>Array.from(row.querySelectorAll(selector)).filter(el=>el.closest('tr')===row);
        const texts=within('div.text');
        const adds=within('a.add[title*="Добавить фрагмент"]');
        const edits=within('a.edit[title*="Редактировать перевод"]');
        const arrows=within('a:has(i.icon-arrow-right),a:has(.icon-arrow-right)');
        if(texts.length>1) return null;
        return {html:texts.length?texts[0].innerHTML:null,add:adds.length,edit:edits.length,arrow:arrows.length};
    });
}"#;
pub(super) fn observe(page: &mut impl RulatePage) -> Result<Vec<Value>> {
    let value = b::call(
        page,
        Command::Evaluate {
            script: OBSERVE,
            argument: Value::Null,
            frame: None,
        },
        "fragment layout unavailable",
    )?;
    let rows = value
        .as_array()
        .filter(|v| !v.is_empty() && v.iter().all(Value::is_object))
        .ok_or("unsupported or paginated fragment layout")?;
    Ok(rows.clone())
}

fn html(row: &Value) -> Option<&str> {
    row["html"].as_str()
}
fn marked(s: &str) -> bool {
    let lower = s.to_lowercase();
    lower.contains(&MARKER.to_lowercase()) && looks_like_ad(s)
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Target {
    Existing(usize),
    Append(usize),
}

pub(super) fn select(rows: &[Value]) -> Result<Target> {
    let mut markers = Vec::new();
    for (i, row) in rows.iter().enumerate() {
        let Some(s) = html(row) else {
            return Err("unresolved empty fragment");
        };
        if marked(s) {
            markers.push(i);
        } else if looks_like_ad(s) {
            return Err("unmarked legacy advertising requires review");
        }
    }
    if markers.len() > 1 {
        return Err("duplicate advertisement markers");
    }
    if let Some(&i) = markers.first() {
        if rows[i]["edit"] != 1 {
            return Err("ambiguous ad edit control");
        }
        return Ok(Target::Existing(i));
    }
    let i = rows
        .len()
        .checked_sub(1)
        .ok_or("no existing chapter fragment")?;
    if rows[i]["add"] != 1 {
        return Err("last fragment has no unique add control");
    }
    Ok(Target::Append(i))
}

const CLICK_ROW: &str = r#"(args)=>{
    const root=document.querySelector('#Tr');
    if(!root || document.querySelector('div.chic-pages')) return false;
    const rows=Array.from(root.querySelectorAll('tr')).filter(row=>
        Array.from(row.querySelectorAll('div.text,div.tools,td.c,td.o')).some(el=>el.closest('tr')===row));
    const contents=rows.map(r=>{
        const texts=Array.from(r.querySelectorAll('div.text')).filter(el=>el.closest('tr')===r);
        return texts.length===1?texts[0].innerHTML:null;
    });
    if(JSON.stringify(contents)!==JSON.stringify(args.before)) return false;
    const row=rows[args.index];
    if(!row)return false;
    const buttons=Array.from(row.querySelectorAll(args.selector)).filter(el=>el.closest('tr')===row);
    if(buttons.length!==1)return false;
    buttons[0].scrollIntoView({block:'center'});
    buttons[0].click();
    return true;
}"#;

pub(super) fn click_row(
    page: &mut impl RulatePage,
    rows: &[Value],
    index: usize,
    selector: &str,
) -> Result<()> {
    let before = rows.iter().map(|r| &r["html"]).collect::<Vec<_>>();
    let result = b::call(
        page,
        Command::Evaluate {
            script: CLICK_ROW,
            argument: json!({"before":before,"index":index,"selector":selector}),
            frame: None,
        },
        "guarded fragment control failed",
    )?;
    if result != true {
        return Err("fragment changed before click");
    }
    Ok(())
}

pub(super) fn open(page: &mut impl RulatePage, task: &AdTask) -> Result<()> {
    open_scoped(
        page,
        task.url(),
        task.book(),
        task.chapter(),
        task.site_user(),
    )
}

pub(super) fn open_scoped(
    page: &mut impl RulatePage,
    url: &str,
    book: i64,
    chapter: i64,
    site_user: i64,
) -> Result<()> {
    b::navigate(page, url, "domcontentloaded")?;
    if b::chapter_id(&b::current_url(page)?, book) != Some(chapter)
        || b::call(page, Command::AccountId, "ad account unavailable")?.as_i64() != Some(site_user)
    {
        return Err("advertisement chapter/account mismatch");
    }
    Ok(())
}

pub(super) fn verify(
    before: &[Value],
    after: &[Value],
    target: Target,
    ad_html: &str,
) -> Result<()> {
    let index = match target {
        Target::Existing(i) => i,
        Target::Append(_) => before.len(),
    };
    let expected_len = before.len() + usize::from(matches!(target, Target::Append(_)));
    if after.len() != expected_len
        || after
            .iter()
            .filter(|row| html(row).is_some_and(marked))
            .count()
            != 1
    {
        return Err("unexpected fragment count or marker");
    }
    for (i, row) in before.iter().enumerate() {
        if i != index && row["html"] != after[i]["html"] {
            return Err("non-ad chapter fragment changed");
        }
    }
    if html(&after[index]) != Some(ad_html) {
        return Err("saved advertisement HTML differs");
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    fn row(html: &str) -> Value {
        json!({"html":html,"add":1,"edit":1,"arrow":0})
    }
    #[test]
    fn marker_can_be_nonlast_but_never_replace_chapter_or_legacy_table() {
        let ad = format!("<!-- {MARKER} --><table>ad</table>");
        let rows = vec![row("body"), row(&ad), row("epilogue")];
        assert_eq!(select(&rows).unwrap(), Target::Existing(1));
        assert!(select(&[row(&ad), row(&ad)]).is_err());
        assert_eq!(select(&[row("body")]).unwrap(), Target::Append(0));
        let mut after = rows.clone();
        let new = format!("<!-- {MARKER} --><table>new</table>");
        after[1] = row(&new);
        assert!(verify(&rows, &after, Target::Existing(1), &new).is_ok());
        after[0] = row("changed");
        assert!(verify(&rows, &after, Target::Existing(1), &new).is_err());
    }
}
