//! Read-only portfolio composition, preserving the existing public API.
use super::{
    catalog_funnel::set_funnel,
    catalog_links::links,
    catalog_model::{field, first, num, rulate_id},
    catalog_read::{catalogs, funnel, read_projects},
};
use crate::Result;
use serde_json::{json, Value};
use std::{collections::BTreeSet, path::Path};

pub fn portfolio(root: &Path, external: Option<&Path>) -> Result<Value> {
    let (china, mut warnings) = catalogs(root, external)?;
    let (projects, warning) = read_projects(root)?;
    if let Some(w) = warning {
        warnings.push(w);
    }
    let (links, ambiguous_p, ambiguous_b) = links(&china, &projects);
    let linked = links.values().cloned().collect::<BTreeSet<_>>();
    let mut rows = Vec::new();
    let empty = Value::Null;
    for (pid, p) in &projects {
        let key = links.get(pid);
        let b = key.and_then(|k| china.get(k)).unwrap_or(&empty);
        let catalog = key.map(|k| k.0.as_str()).unwrap_or("");
        let toc = num(b, "toc_count");
        rows.push(json!({"key":format!("project:{pid}"),"china_book_id":key.map(|k|k.1).unwrap_or(0),"catalog":catalog,
            "catalog_db_path":field(b,"catalog_db_path"),"catalog_created_at":field(b,"created_at"),"catalog_cn_title":field(b,"cn_title"),"project_id":pid,
            "title":first(&[field(b,"ru_title"),field(p,"title_ru"),field(b,"cn_title")]),"cn_title":field(b,"cn_title"),"rulate_id":num(p,"rulate_book_id"),
            "rulate_status":first(&[field(b,"rulate_status"),"mine"]).to_lowercase(),"lifecycle_status":first(&[field(p,"lifecycle_status"),"active"]).to_lowercase(),
            "account":field(p,"account_login"),"boosty_account":field(p,"boosty_account"),"toc_count":if toc==0{num(p,"rulate_chapter_count")}else{toc},
            "collected":num(p,"collected"),"translated":num(p,"translated"),"rulate_in_db":num(p,"rulate_in_db"),"boosty_posts":num(p,"boosty_posts"),
            "source_url":field(b,"source_url"),"source_linked":num(p,"source_count")!=0,"needs_review":ambiguous_p.contains(pid),
            "origin":if key.is_none(){"Full Cycle App"}else if catalog=="full"{"Обе базы"}else{"Full Cycle + China Manager"}}));
    }
    for (k, b) in &china {
        if linked.contains(k) {
            continue;
        }
        let fallback_title = format!("Книга ('{}', {})", k.0, k.1);
        let toc = num(b, "toc_count");
        rows.push(json!({"key":format!("{}:{}",k.0,k.1),"china_book_id":k.1,"catalog":k.0,
            "catalog_db_path":field(b,"catalog_db_path"),"catalog_created_at":field(b,"created_at"),"catalog_cn_title":field(b,"cn_title"),"project_id":0,
            "title":first(&[field(b,"ru_title"),field(b,"cn_title"),field(b,"en_title"),&fallback_title]),"cn_title":field(b,"cn_title"),
            "rulate_id":rulate_id(field(b,"rulate_url")),"rulate_status":first(&[field(b,"rulate_status"),"unknown"]).to_lowercase(),"lifecycle_status":"candidate",
            "account":"","boosty_account":"","toc_count":if toc==0{num(b,"chapter_count")}else{toc},"collected":0,"translated":0,"rulate_in_db":0,"boosty_posts":0,
            "source_url":field(b,"source_url"),"source_linked":false,"needs_review":ambiguous_b.contains(k),
            "origin":match k.0.as_str(){"full"=>"Каталог Full Cycle","standalone"=>"China Manager",_=>"Внешний China Manager"}}));
    }
    let choices = funnel(root)?;
    for row in &mut rows {
        set_funnel(row, &choices)?;
    }
    rows.sort_by(|a, b| {
        field(a, "title")
            .to_lowercase()
            .cmp(&field(b, "title").to_lowercase())
            .then_with(|| field(a, "key").cmp(field(b, "key")))
    });
    Ok(
        json!({"books":rows,"warnings":warnings,"china_count":china.len(),"project_count":projects.len(),"linked_count":links.len(),"ambiguous_count":ambiguous_p.len()+ambiguous_b.len()}),
    )
}
