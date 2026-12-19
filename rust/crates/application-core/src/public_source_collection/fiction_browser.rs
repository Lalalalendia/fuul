//! Visible, user-controlled browser only. One session for a review/capture job.
//! No HTTP fallback, automated login, challenge solving, or hidden chapter data.
use super::{dynamic_catalog::fresh_directory, identity::Book};
use crate::browser_runtime::{BrowserConfig, BrowserSession, WebDriver};
use fuul_source_core::{
    profile_reader::{banxia_catalog, banxia_chapter},
    reader_page::{fiction_catalog, fiction_chapter, FictionText, TocEntry},
};
use serde_json::Value;
use std::{
    fs,
    path::PathBuf,
    sync::mpsc::{self, Receiver, Sender},
    thread::{self, JoinHandle},
    time::{Duration, Instant},
};
use tokio::sync::oneshot;

type Result<T> = std::result::Result<T, String>;

const BANXIA_DOM: &str = r#"
const visible = e => !!e && !!e.getClientRects().length &&
  getComputedStyle(e).visibility === 'visible' && getComputedStyle(e).opacity !== '0';
const blocked = /checking your browser|just a moment|access denied|verify you are human|too many requests/i.test(document.title)
  || [...document.querySelectorAll('#challenge-form,#cf-challenge-running,iframe[src*="captcha"],form[action*="captcha"]')].some(visible);
const restricted = [...document.querySelectorAll('.content-truncated-overlay,.login-prompt,.paywall-overlay')].some(visible)
  || /sign in to continue|login to access|subscription required/i.test(document.title);
const base = {url:location.href,ready:document.readyState==='complete',blocked,restricted};
if (blocked || restricted || !base.ready) return base;
const unique = selectors => {
  for (const selector of selectors) {
    const nodes = [...document.querySelectorAll(selector)].filter(visible);
    if (nodes.length > 1) return null;
    if (nodes.length === 1) return nodes[0];
  }
  return null;
};
const controls = [...document.querySelectorAll('a,button')].filter(visible);
const nextPage = controls.some(e=>/^(下一[页頁]|下[页頁])(?:繼續閱讀|继续阅读)?$/.test(e.innerText.trim()));
if (arguments[0] === 'catalog') {
  const root = unique(['#allchapter','#tab_chapters','ul.gustime','.catalog','.chapter-list']);
  if (!root || nextPage || [...document.querySelectorAll('#loadmore,a.more-btn')].some(visible)) return base;
  const counts = new Set([...document.querySelectorAll('a,button,li,h2,h3,span')].filter(visible)
    .map(e=>e.innerText.trim().match(/^(?:目[錄录]|章[節节]列表)\s*[（(]\s*(\d+)\s*章?\s*[）)]$/))
    .filter(Boolean).map(m=>Number(m[1])));
  if (counts.size !== 1) return base;
  const rows = [...root.querySelectorAll('a[href]')].filter(visible).map(a=>({url:a.href,title:a.innerText.trim()}));
  return {...base,count:[...counts][0],rows:rows.length<=5000?rows:null,complete:true};
}
const tw = location.hostname === 'www.banxiatw.com';
const title = unique(tw?['.style_h1']:['.post-title']);
const body = unique(tw?['.content']:['#nr1']);
if (!title || !body || nextPage) return base;
const nodes = [body,...body.querySelectorAll('*')].filter(visible);
const normalOrder = nodes.every(e=>{
  const style=getComputedStyle(e);
  return style.direction === 'ltr' && !style.unicodeBidi.includes('override')
    && style.writingMode === 'horizontal-tb';
});
const end = controls.some(e=>/^(下一章|返回目[錄录]|目[錄录])$/.test(e.innerText.trim()));
const text = body.innerText;
return {...base,title:title.innerText,text:text.length<=2000000?text:null,
  normal_order:normalOrder,complete:end};
"#;

const DOM: &str = r#"
const visible = e => !!e && !!e.getClientRects().length &&
  getComputedStyle(e).visibility !== 'hidden' && getComputedStyle(e).opacity !== '0';
const blocked = /checking your browser|just a moment|access denied|verify you are human|too many requests/i.test(document.title)
  || Array.from(document.querySelectorAll('#challenge-form,#cf-challenge-running,iframe[src*="captcha"],form[action*="captcha"]')).some(visible);
const restricted = !!document.querySelector('.content-truncated-overlay,.login-prompt,.paywall-overlay')
  || /sign in to continue|login to access|subscription required/i.test(document.title);
const unique = sel => { const nodes = [...document.querySelectorAll(sel)].filter(visible); return nodes.length === 1 ? nodes[0] : null; };
const base = {url:location.href,ready:document.readyState==='complete',blocked,restricted};
if (blocked || restricted || !base.ready) return base;
if (arguments[0] === 'catalog') {
  const title = unique('h1.novel-title'), count = unique('.chapter-list .chapter-count');
  const data = document.querySelectorAll('script#__NUXT_DATA__[type="application/json"]');
  const payload = data.length===1 ? data[0].textContent : null;
  return {...base, title:title?.innerText || null, count:count?.innerText || null,
    payload:payload && payload.length<=8000000?payload:null};
}
const title = unique('.chapter-article-title'), body = unique('.chapter-article .chapter-text');
if (!title || !body) return base;
const paragraphs = [...body.querySelectorAll('p')];
if (!paragraphs.length || paragraphs.some(p=>!visible(p))) return base;
const texts = paragraphs.map(p=>p.innerText);
if (texts.reduce((n,t)=>n+t.length,0)>2000000) return base;
return {...base,title:title.innerText,paragraphs:texts};
"#;

enum Target {
    Catalog,
    Chapter { url: String, title: String },
}

enum Output {
    Catalog(Vec<TocEntry>),
    Chapter(FictionText),
}

struct Request {
    target: Target,
    reply: oneshot::Sender<Result<Output>>,
}

pub(super) struct Browser {
    sender: Option<Sender<Request>>,
    worker: Option<JoinHandle<()>>,
}

impl Browser {
    pub(super) fn new(book: Book, driver: PathBuf) -> Result<Self> {
        let (sender, receiver) = mpsc::channel();
        let worker = thread::Builder::new()
            .name("fuul-fictionzone".into())
            .spawn(move || worker(book, driver, receiver))
            .map_err(|_| "cannot start public browser worker")?;
        Ok(Self {
            sender: Some(sender),
            worker: Some(worker),
        })
    }

    async fn read(&self, target: Target) -> Result<Output> {
        let (reply, receive) = oneshot::channel();
        self.sender
            .as_ref()
            .ok_or("public browser worker closed")?
            .send(Request { target, reply })
            .map_err(|_| "public browser worker unavailable")?;
        receive
            .await
            .map_err(|_| "public browser worker exited without a result".to_owned())?
    }

    pub(super) async fn catalog(&self) -> Result<Vec<TocEntry>> {
        match self.read(Target::Catalog).await? {
            Output::Catalog(rows) => Ok(rows),
            _ => Err("unexpected public browser worker result".into()),
        }
    }

    pub(super) async fn chapter(&self, url: &str, title: &str) -> Result<FictionText> {
        match self
            .read(Target::Chapter {
                url: url.into(),
                title: title.into(),
            })
            .await?
        {
            Output::Chapter(page) => Ok(page),
            _ => Err("unexpected public browser worker result".into()),
        }
    }
}

impl Drop for Browser {
    fn drop(&mut self) {
        self.sender.take();
        if let Some(worker) = self.worker.take() {
            let _ = worker.join();
        }
    }
}

fn output(book: &Book, target: &Target, snapshot: &Value) -> Result<Output> {
    if let Some(profile) = book.profile_book().filter(|profile| profile.browser_only()) {
        return match target {
            Target::Catalog => banxia_catalog(profile, snapshot)
                .map(Output::Catalog)
                .map_err(Into::into),
            Target::Chapter { title, .. } => banxia_chapter(snapshot, title)
                .map(|page| {
                    Output::Chapter(FictionText {
                        title: page.title,
                        text: page.text,
                    })
                })
                .map_err(Into::into),
        };
    }
    match target {
        Target::Catalog => {
            if snapshot["title"]
                .as_str()
                .is_none_or(|s| s.trim().is_empty())
            {
                return Err("missing visible FictionZone title".into());
            }
            let count = snapshot["count"]
                .as_str()
                .ok_or("missing visible chapter count")?;
            let raw = snapshot["payload"]
                .as_str()
                .ok_or("missing Nuxt catalogue")?;
            fiction_catalog(book.id(), count, raw)
                .map(Output::Catalog)
                .map_err(Into::into)
        }
        Target::Chapter { title, .. } => fiction_chapter(snapshot, title)
            .map(Output::Chapter)
            .map_err(Into::into),
    }
}

fn target_url(book: &Book, target: &Target) -> Result<(String, &'static str)> {
    match target {
        Target::Catalog => Ok((book.toc_url(), "catalog")),
        Target::Chapter { url, .. } => {
            book.check_chapter(url).map_err(|e| e.to_string())?;
            Ok((url.clone(), "chapter"))
        }
    }
}

fn sample(page: &WebDriver, url: &str, kind: &str, script: &str) -> Result<Option<Value>> {
    // The user may temporarily navigate elsewhere to sign in. Never inspect
    // other pages or drive the login/verification UI.
    if page.window_count()? != 1 || page.url()? != url {
        return Ok(None);
    }
    let value = page.script(script, vec![Value::String(kind.to_owned())])?;
    if value["url"].as_str() != Some(url)
        || value["ready"] != true
        || value["blocked"] != false
        || value["restricted"] != false
    {
        return Ok(None);
    }
    Ok(Some(value))
}

fn read(page: &WebDriver, book: &Book, target: &Target) -> Result<Output> {
    let (url, kind) = target_url(book, target)?;
    let script = if book
        .profile_book()
        .is_some_and(|profile| profile.browser_only())
    {
        BANXIA_DOM
    } else {
        DOM
    };
    page.navigate(&url, 25_000)?;
    eprintln!("PUBLIC_BROWSER_WAIT: finish any manual sign-in or verification in Chrome, then return to the selected page");
    let started = Instant::now();
    let mut previous = None;
    while started.elapsed() < Duration::from_secs(180) {
        if let Some(value) = sample(page, &url, kind, script)? {
            if previous.as_ref() == Some(&value) {
                if let Ok(result) = output(book, target, &value) {
                    return Ok(result);
                }
            }
            previous = Some(value);
        } else {
            previous = None;
        }
        thread::sleep(Duration::from_secs(1));
    }
    Err("Public browser: complete authorized page was not confirmed; no preview saved".into())
}

fn serve(book: &Book, browser: &mut BrowserSession, receiver: Receiver<Request>) {
    for request in receiver {
        let result = browser
            .page()
            .and_then(|page| read(page, book, &request.target));
        let failed = result.is_err();
        if request.reply.send(result).is_err() || failed {
            break;
        }
    }
}

fn worker(book: Book, driver: PathBuf, receiver: Receiver<Request>) {
    let Ok(directory) = fresh_directory() else {
        return;
    };
    let config = BrowserConfig {
        driver,
        chrome: None,
        profiles_root: directory.clone(),
        account: 1,
        login: String::new(),
        headless: false,
    };
    let mut browser = match BrowserSession::launch(config) {
        Ok(browser) => browser,
        Err(error) => {
            if let Ok(request) = receiver.recv() {
                let _ = request.reply.send(Err(error));
            }
            return;
        }
    };
    serve(&book, &mut browser, receiver);
    if browser.close().is_ok() {
        if fs::remove_dir_all(&directory).is_err() {
            eprintln!("FictionZone temporary profile cleanup not confirmed");
        }
    } else {
        eprintln!("FictionZone Chrome shutdown not confirmed");
    }
}
