//! Fixed operation adapter; no arbitrary SQL and no unmarked profile writes.
use fuul_storage_core::{project_store::ProjectStore,Result};
use serde_json::{json,Value};
use std::{env,io::{self,BufRead},path::PathBuf};
fn id(v:&Value,key:&str)->Result<i64>{v[key].as_i64().ok_or_else(||format!("missing integer {key}").into())}
fn text<'a>(v:&'a Value,key:&str)->Result<&'a str>{v[key].as_str().ok_or_else(||format!("missing string {key}").into())}
fn flag(v:&Value,key:&str)->Result<bool>{v[key].as_bool().ok_or_else(||format!("missing flag {key}").into())}
fn indexes(v:&Value)->Result<Vec<i64>>{
    v["indexes"].as_array().ok_or("missing indexes")?.iter().map(|n|n.as_i64().ok_or_else(||"invalid index".into())).collect()
}
fn execute(store:&mut ProjectStore,v:&Value)->Result<Value>{
    Ok(match text(v,"op")?{
        "accounts"=>json!(store.list_accounts()?),
        "add_account"=>json!(store.add_account(text(v,"login")?,id(v,"site_id")?,text(v,"url")?,text(v,"agent")?)?),
        "projects"=>json!(store.list_project_ids(v["account"].as_i64())?),
        "project"=>store.get_project(id(v,"project")?)?,
        "add_project"=>json!(store.add_project(id(v,"book")?,text(v,"url")?,text(v,"title")?,id(v,"account")?,id(v,"count")?)?),
        "pin"=>{store.set_pinned(id(v,"project")?,flag(v,"value")?)?;Value::Null},
        "lifecycle"=>{store.set_lifecycle(id(v,"project")?,text(v,"value")?)?;Value::Null},
        "prompt"=>store.get_prompt(id(v,"project")?)?,
        "save_prompt"=>{store.save_prompt(id(v,"project")?,text(v,"name")?,text(v,"text")?)?;Value::Null},
        "sources"=>json!(store.stored_sources(id(v,"project")?)?),
        "chapters"=>json!(store.list_chapters(id(v,"source")?)?),
        "chapter"=>store.get_chapter(id(v,"source")?,id(v,"index")?)?,
        "edit_source"=>{store.save_source_edit(id(v,"source")?,id(v,"index")?,text(v,"text")?)?;Value::Null},
        "auto_check"=>{store.set_auto_check(id(v,"source")?,flag(v,"value")?)?;Value::Null},
        "glossary"=>json!(store.list_glossary(id(v,"project")?)?),
        "replace_glossary"=>json!(store.replace_glossary(id(v,"project")?,v["items"].as_array().ok_or("missing glossary")?)?),
        "save_source"=>json!(store.save_source_chapters(id(v,"source")?,v["items"].as_array().ok_or("missing chapters")?)?),
        "range"=>json!(store.chapters_range(id(v,"source")?,id(v,"start")?,v["end"].as_i64(),flag(v,"saved")?)?),
        "by_indexes"=>json!(store.chapters_by_indexes(id(v,"source")?,&indexes(v)?,flag(v,"saved")?)?),
        "save_translations"=>{
            let items=v["items"].as_array().ok_or("missing translations")?.iter().map(fuul_storage_core::project_store::PreparedTranslation::from_prepared_payload).collect::<Result<Vec<_>>>()?;
            json!(store.save_prepared_translations(id(v,"source")?,&items)?)
        },
        "edit_translation"=>{store.save_prepared_edit(id(v,"source")?,id(v,"index")?,text(v,"html")?,text(v,"text")?)?;Value::Null},
        "cleanup_translation"=>{store.save_translation_cleanup(id(v,"source")?,id(v,"index")?,text(v,"html")?,text(v,"text")?)?;Value::Null},
        "clear_translation"=>{store.clear_translation(id(v,"source")?,id(v,"index")?)?;Value::Null},
        "translated_texts"=>json!(store.translated_texts(id(v,"source")?)?),
        "mark_failed"=>json!(store.mark_translation_failed(id(v,"source")?,&indexes(v)?,text(v,"error")?)?),
        "retryable"=>json!(store.retryable_failed_indexes(id(v,"source")?,&indexes(v)?)?),
        _=>return Err("unknown operation".into()),
    })
}
fn main()->Result<()>{
    let path=PathBuf::from(env::args_os().nth(1).ok_or("missing database path")?);
    if std::fs::read(path.parent().ok_or("missing parent")?.join(".fuul-test-profile"))?!=b"disposable\n"{return Err("disposable profile required".into());}
    let mut store=ProjectStore::open_existing(&path)?;
    for line in io::stdin().lock().lines(){
        let value:Value=serde_json::from_str(&line?)?;
        let answer=match execute(&mut store,&value){Ok(v)=>json!({"ok":true,"value":v}),Err(e)=>json!({"ok":false,"error":e.to_string()})};
        println!("{}",serde_json::to_string(&answer)?);
    }
    Ok(())
}
