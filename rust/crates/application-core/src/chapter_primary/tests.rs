use super::{run,PrimaryChapter,Sender};
use crate::{chapter_finalize::LocalChapter,chapter_publish::PublishChapter,types::Result,Execution,KeyLease,Request,Session};
use fuul_provider_core::{network::Config,transport::{Attempt,Cancellation}};
use fuul_source_core::{chapter_pipeline,epub_export,epub_import,translation_atoms};
use fuul_storage_core::{queue::Queue,quality_store::QualityStore};
use serde_json::{json,Map,Value};
use std::{fs,path::{Path,PathBuf},sync::atomic::{AtomicU64,Ordering},time::{SystemTime,UNIX_EPOCH}};

static NEXT:AtomicU64=AtomicU64::new(0);

struct Fixture {
    session:Option<Session>,
    root:PathBuf,
    queue:Queue,
    project:PathBuf,
    rows:Vec<Value>,
    settings:Value,
    cancel:Cancellation,
    drain:Cancellation,
}

impl Fixture {
    fn new() -> Self {
        let root=std::env::temp_dir().join(format!("fuul-primary-{}-{}-{}",std::process::id(),
            SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos(),NEXT.fetch_add(1,Ordering::Relaxed)));
        fs::create_dir(&root).unwrap();
        let project=root.join("project");
        fs::create_dir(&project).unwrap();
        let epub=root.join("book.epub");
        epub_export::create(&epub,&epub_export::Book {
            title:"书".into(),author:"Author".into(),language:"zh".into(),
            uuid:"urn:uuid:00000000-0000-0000-0000-000000000001".into(),
            chapters:vec![epub_export::Chapter {filename:"chapter.xhtml".into(),title:"标题".into(),
                content:"<html><body><h1>第一章</h1><p>原文第一段。</p><p>原文第二段。</p></body></html>".into()}],
            resources:Vec::new(),cover:None
        }).unwrap();
        let chapter=epub_import::inspect_epub(&epub).unwrap()[0].internal_path.clone();
        let source=epub_import::read_original_chapter(&epub,&chapter).unwrap();
        let prepared=chapter_pipeline::prepare(&source,&chapter,"j0").unwrap();
        let rows=translation_atoms::domain_rows(prepared["atoms"].as_array().unwrap());
        assert!(rows.len()>=2);
        let queue=Queue::new().unwrap();
        queue.add("parent",&json!(["epub",epub.to_str().unwrap(),chapter]),0,0.0).unwrap();
        queue.claim("worker").unwrap().unwrap();
        let provider=json!({"models":{"test":{"id":"m","rpd":10,"rpm":0,"max_output_tokens":8192,"min_thinking_budget":false}}});
        let session=Session::open(provider,&json!({}),vec!["synthetic-key".into()],&root.join("rpd.sqlite3"),Config::new(2,0.0)).unwrap();
        Self {session:Some(session),root,queue,project,rows,settings:json!({"stream":false}),
            cancel:Cancellation::default(),drain:Cancellation::default()}
    }

    fn input(&self) -> PrimaryChapter<'_> {
        PrimaryChapter {
            publication:PublishChapter {
                local:LocalChapter {parent:"parent",worker:"worker",source_hash:"",chapter_no:1,
                    document:"",glossary:&[],review_directory:&self.root},
                project:&self.project,output_directory:Path::new("translated"),suffix:"_ru.xhtml",
                provider:Some("Gemini"),overwrite:false,now:100.0,
            },
            request:Request {model_id:"m",settings:&self.settings,role:"translation",
                cancel:&self.cancel,drain:&self.drain},
            job:"j0",custom_prompt:"Литературный стиль",glossary_context:""
        }
    }

    fn response(&self,partial:bool) -> String {
        let count=self.rows.len()-usize::from(partial);
        self.rows[..count].iter().enumerate().map(|(i,row)| {
            json!({"job_id":"j0","covers":row[1],"translation":match i {
                0=>"Глава первая",1=>"Герой вошёл в комнату.",_=>"За окном наступил вечер."
            }}).to_string()
        }).collect::<Vec<_>>().join("\n")
    }

    fn count(&self) -> usize {
        self.session.as_ref().unwrap().ledger.timestamps("synthetic-key","m").unwrap().len()
    }
}

impl Drop for Fixture {
    fn drop(&mut self) {
        self.session.take();
        if let Err(error)=fs::remove_dir_all(&self.root) {
            if !std::thread::panicking() {panic!("fixture cleanup: {error}");}
        }
    }
}

struct Recorded(Option<Value>);
impl Sender for Recorded {
    async fn send(&mut self,lease:&KeyLease<'_>,request:Request<'_>)->Result<Execution> {
        assert!(request.settings["prompt"].as_str().unwrap().contains("RUNTIME RENDER-DOMAIN CONTRACT"));
        assert!(request.settings["system_instruction"].is_null());
        lease.execute_with(request, |_| {
            let outcome=self.0.take().expect("unexpected second provider start");
            async move {Ok(Attempt {http_status:Some(200),auth_verified:true,outcome})}
        }).await
    }
}

#[tokio::test]
async fn primary_complete_and_local_retry_after_failed_map() {
    let fixture=Fixture::new();
    let lease=fixture.session.as_ref().unwrap().lease_key().unwrap().unwrap();
    let mut sender=Recorded(Some(json!({"status":"ok","text":fixture.response(false)})));
    let map=fixture.project.join("translation_map.json");
    fs::write(&map,b"invalid").unwrap();
    assert!(run(&lease,&fixture.queue,fixture.input(),&mut sender).await.is_err());
    assert_eq!(fixture.count(),1);
    let saved=fixture.queue.finalization_view("parent","worker").unwrap().unwrap();
    assert_eq!(saved.payload()[3]["recovery_checkpoint"]["_fuul_primary_complete"],true);
    fs::write(&map,b"{}").unwrap();
    let result=run(&lease,&fixture.queue,fixture.input(),&mut sender).await.unwrap();
    assert_eq!(result["status"],"COMPLETED");
    assert_eq!(fixture.count(),1);
    let store=QualityStore::open(&fixture.project).unwrap();
    let revision=result["revision_id"].as_i64().unwrap();
    assert!(!store.provenance(revision).unwrap().is_empty());
    assert!(fixture.queue.claim("other").unwrap().is_none());
}

#[tokio::test]
async fn partial_primary_is_held_then_completed_without_new_primary_call() {
    let fixture=Fixture::new();
    let lease=fixture.session.as_ref().unwrap().lease_key().unwrap().unwrap();
    let mut sender=Recorded(Some(json!({"status":"error","kind":"PARTIAL_GENERATION","reason":"MAX_TOKENS",
        "partial_text":fixture.response(true)})));
    let result=run(&lease,&fixture.queue,fixture.input(),&mut sender).await.unwrap();
    assert_eq!(result["status"],"DEFERRED");
    assert_eq!(fixture.count(),1);
    let rows=fixture.queue.claim_debts("repair",24,12000,101.0).unwrap();
    assert_eq!(rows.len(),1);
    let row=&rows[0];
    let payload=&row["payload"];
    let mut accepted=Map::new();
    accepted.insert(row["debt_id"].as_str().unwrap().to_owned(),json!({
        "scope_hash":payload["scope_hash"],"atom_ids":payload["atom_ids"],
        "segments":[{"segment_id":"s","covers":payload["atom_ids"],"translation":"Последняя часть. Герой продолжил путь."}]}));
    fixture.queue.complete_debts("repair",&accepted,&Map::new(),102.0).unwrap();
    fixture.queue.claim("worker").unwrap().unwrap();
    let result=run(&lease,&fixture.queue,fixture.input(),&mut sender).await.unwrap();
    assert_eq!(result["status"],"COMPLETED");
    assert_eq!(fixture.count(),1);
}

#[tokio::test]
async fn provider_stop_does_not_invent_coverage() {
    let fixture=Fixture::new();
    let lease=fixture.session.as_ref().unwrap().lease_key().unwrap().unwrap();
    let mut sender=Recorded(Some(json!({"status":"error","kind":"PROVIDER_UNAVAILABLE","reason":"HTTP 503"})));
    let result=run(&lease,&fixture.queue,fixture.input(),&mut sender).await.unwrap();
    assert_eq!(result["status"],"PROVIDER_STOP");
    assert_eq!(fixture.count(),1);
    let view=fixture.queue.finalization_view("parent","worker").unwrap().unwrap();
    assert!(view.payload()[3]["recovery_checkpoint"].is_null());
    assert!(view.debts().is_empty());
}
