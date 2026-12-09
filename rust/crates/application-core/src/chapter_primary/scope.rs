//! Owned source read and canonical source-unit preflight before RPD.
use crate::{chapter_publish::{publish_deferred_chapter, PublishChapter},types::{Error,Result}};
use fuul_source_core::{chapter_context, chapter_pipeline, epub_import, translation_prompt};
use fuul_storage_core::{quality_store::{document_id,QualityStore},queue::{Finalization,Queue}};
use serde_json::{json,Value};
use std::path::Path;

pub(super) struct Owned {
    pub view:Finalization,
    pub chapter:String,
    pub source:String,
    pub hash:String,
    pub document:String,
}

impl Owned {
    pub(super) fn load(queue:&Queue, input:&PublishChapter<'_>) -> Result<Option<Self>> {
        let Some(view)=queue.finalization_view(input.local.parent,input.local.worker).map_err(|_| Error::Storage)? else {
            return Ok(None);
        };
        let payload=view.payload();
        if payload[0]!="epub" {
            return Err(Error::InvalidConfiguration);
        }
        let epub=payload[1].as_str().ok_or(Error::InvalidConfiguration)?;
        let chapter=payload[2].as_str().ok_or(Error::InvalidConfiguration)?.to_owned();
        let source=epub_import::read_original_chapter(Path::new(epub),&chapter).map_err(|_| Error::Storage)?;
        let hash=chapter_context::sha(&source);
        let document=document_id(&chapter,&source);
        if !input.local.source_hash.is_empty() && input.local.source_hash!=hash {
            return Err(Error::InvalidConfiguration);
        }
        let saved=&payload[3]["recovery_checkpoint"];
        if saved.is_object() && saved["source_hash"]!=hash {
            return Err(Error::InvalidConfiguration);
        }
        Ok(Some(Self { view,chapter,source,hash,document }))
    }

    pub(super) fn saved(&self) -> bool {
        !self.view.payload()[3]["recovery_checkpoint"].is_null()
    }

    pub(super) fn prepare(&self,input:&PublishChapter<'_>,job:&str) -> Result<Value> {
        if !self.view.debts().is_empty() || !self.view.payload()[3]["partial_translation"].is_null() {
            return Err(Error::InvalidConfiguration);
        }
        let prepared=chapter_pipeline::prepare(&self.source,&self.chapter,job).map_err(|_| Error::InvalidConfiguration)?;
        let atoms=prepared["atoms"].as_array().ok_or(Error::InvalidConfiguration)?;
        if !atoms.is_empty() {
            let mut store=QualityStore::open(input.project).map_err(|_| Error::Storage)?;
            let snapshot=store.register_source(&self.chapter,&self.source,input.now).map_err(|_| Error::Storage)?;
            chapter_pipeline::canonical_source_ids(atoms,&snapshot.document_id,&snapshot.units)
                .map_err(|_| Error::InvalidConfiguration)?;
        }
        Ok(prepared)
    }

    pub(super) fn publish(&self,queue:&Queue,input:PublishChapter<'_>) -> Result<Value> {
        publish_deferred_chapter(queue,PublishChapter {
            local:crate::chapter_finalize::LocalChapter { source_hash:&self.hash,document:&self.document,..input.local },
            ..input
        })
    }
}

pub(super) fn settings(base:&Value,prepared:&Value,job:&str,custom:&str,glossary:&str) -> Result<Value> {
    let atoms=prepared["atoms"].as_array().ok_or(Error::InvalidConfiguration)?;
    let prompt=translation_prompt::coverage_prompt(atoms,job,custom,glossary).map_err(|_| Error::InvalidConfiguration)?;
    let mut settings=base.clone();
    settings["prompt"]=json!(prompt);
    settings["system_instruction"]=Value::Null;
    settings["allow_incomplete"]=json!(false);
    settings["max_output_tokens"]=Value::Null;
    settings["_fuul_model_output_limit"]=json!(false);
    Ok(settings)
}
