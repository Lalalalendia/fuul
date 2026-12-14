//! A stable, account-bound TOC snapshot is required before local replacement.
use super::access::{authorized, evaluate};
use crate::rulate_publishing::{
    browser::{self as b, RulatePage},
    runner::PublishClock,
};
use chrono::NaiveDateTime;
use fuul_source_core::rulate_snapshot::normalize;
use fuul_storage_core::{
    project_store::{publishing::sync::SyncScope, ProjectStore},
    Result,
};
use serde_json::Value;

const SNAPSHOT: &str = r####"() => {
            let siteStatus = '';
            let statusLabelFound = false;
            let bookmarkCount = null;
            // Most 2026 Rulate pages put the detail lists in four separate
            // dl.info tables in a sibling .span4.sr, OUTSIDE article / #Info.
            const excluded = 'aside, .recommendations, .recommendation, .related, .ads, .advertisement, .advertising, .row-books-swiper, .row-book';
            const bookRoot = document.querySelector('#Info') || document.querySelector('.book-info');
            const article = (bookRoot && typeof bookRoot.closest === 'function' && bookRoot.closest('article')) || document.querySelector('article');
            const column = article && typeof article.closest === 'function' ? article.closest('section, .span8') : null;
            const row = column && column.parentElement && column.parentElement.classList && column.parentElement.classList.contains('row') ? column.parentElement : null;
            const infos = [];
            const addInfos = root => {
                if (!root) return;
                const found = root.querySelectorAll ? Array.from(root.querySelectorAll('dl.info')) :
                    (root.querySelector ? [root.querySelector('dl.info')].filter(Boolean) : []);
                for (const info of found) {
                    if (!info || (typeof info.closest === 'function' && info.closest(excluded))) continue;
                    if (!infos.includes(info)) infos.push(info);
                }
            };
            addInfos(row);
            if (!infos.length) addInfos(bookRoot);
            if (!infos.length) {
                for (const selector of ['main', 'article', '#content', '#main']) {
                    addInfos(document.querySelector(selector));
                    if (infos.length) break;
                }
            }
            if (!infos.length && document.querySelector('h1')) {
                const others = [...document.querySelectorAll('dl.info')].filter(
                    node => typeof node.closest !== 'function' || !node.closest(excluded)
                );
                if (others.length === 1) infos.push(others[0]);
            }
            for (const info of infos) {
                for (const dt of info.querySelectorAll('dt')) {
                    const label = (dt.innerText || dt.textContent || '').replace(/\s+/g, ' ').trim().toLowerCase().replace(/[\s:]+$/g, '').replace(/ё/g, 'е');
                    if (label === 'в закладках') {
                        let dd = dt.nextElementSibling;
                        while (dd && dd.tagName && dd.tagName.toLowerCase() !== 'dd') dd = dd.nextElementSibling;
                        if (dd) {
                            const link = dd.querySelector ? dd.querySelector('#bookmark_stat') : null;
                            const text = ((link && (link.innerText || link.textContent)) || dd.innerText || dd.textContent || '').replace(/\u00a0|\u202f/g, ' ').trim();
                            const match = text.match(/^(\d[\d\s.,]*?)(?=\s*(?:чел|пользоват|\(|$))/i);
                            if (match) {
                                const digits = match[1].replace(/\D/g, '');
                                if (digits) bookmarkCount = Number(digits);
                            }
                        }
                    }
                    if (!label.startsWith('состояние перевода')) continue;
                    statusLabelFound = true;
                    let dd = dt.nextElementSibling;
                    while (dd && dd.tagName && dd.tagName.toLowerCase() !== 'dd') dd = dd.nextElementSibling;
                    if (dd) siteStatus = (dd.innerText || dd.textContent || '').replace(/\s+/g, ' ').trim();
                    // Other rows (including bookmarks) may follow the status row.
                }
            }
            // Current Rulate layout keeps the real book cover in:
            //   #Info .images .slick ... <img src="/i/book/...">
            // Older pages used .book-img.  Restrict the lookup to those book-info
            // containers so recommendation/ad cards can never be mistaken for the cover.
            const coverRoot = document.querySelector('#Info .images') || document.querySelector('.book-img');
            let img = null;
            if (coverRoot) {
                img = coverRoot.querySelector('img[src*="/i/book/"]') ||
                    coverRoot.querySelector('img[data-src*="/i/book/"]') ||
                    coverRoot.querySelector('img[data-original*="/i/book/"]') ||
                    coverRoot.querySelector('img');
            }
            let coverUrl = '';
            if (img) {
                const candidates = [
                    img.currentSrc,
                    img.getAttribute('src'),
                    img.getAttribute('data-src'),
                    img.getAttribute('data-original'),
                ];
                const raw = (candidates.find(value => (value || '').includes('/i/book/')) || '').trim();
                if (raw) {
                    try { coverUrl = new URL(raw, location.origin).href; } catch (_) { coverUrl = raw; }
                }
            }
            const items = [];
            for (const tr of document.querySelectorAll('tr.chapter_row')) {
                const titleCell = tr.querySelector('td.t');
                const a = titleCell ? titleCell.querySelector('a[href]') : null;
                if (!a) continue;
                let href = (a.getAttribute('href') || '').trim();
                for (const suffix of ['/ready_new', '/ready', '/read']) {
                    if (href.endsWith(suffix)) href = href.slice(0, -suffix.length);
                }
                let paid = false;
                for (const td of tr.querySelectorAll('td')) {
                    const txt = (td.innerText || td.textContent || '').replace(/\s+/g, ' ').trim();
                    if (/^\d+\s*\(\d+\)$/.test(txt)) { paid = true; break; }
                }
                const titleText = (titleCell.innerText || titleCell.textContent || '').replace(/\s+/g, ' ').trim();
                const rowText = (tr.innerText || tr.textContent || '').replace(/\s+/g, ' ').trim();
                const delayed = !!titleCell.querySelector('i.icon-time, .icon-time') ||
                    /\b\d{1,2}\s+[А-Яа-яA-Za-z]{3,}\s+в\s+\d{1,2}(?::\d{2})?\s*ч?\b/.test(titleText);
                items.push({
                    dataId: (tr.getAttribute('data-id') || '').trim(),
                    rowId: (tr.getAttribute('id') || '').trim(),
                    title: (a.textContent || '').trim(),
                    href,
                    isPaid: paid,
                    isDelayed: delayed,
                    scheduleText: delayed ? rowText : '',
                    chapterStatus: '3',
                });
            }
            const bookDetected = statusLabelFound || bookmarkCount !== null || !!document.querySelector('#Info .images') || !!document.querySelector('.book-img') || items.length > 0;
            const rows = Array.from(document.querySelectorAll('tr.chapter_row'));
            const tables = new Set(rows.map(r => r.closest('table')));
            const table = rows.length ? rows[0].closest('table') :
                document.querySelector('#Chapters table, #chapters table, table#Chapters, table#chapters');
            const pagination = table && table.parentElement && table.parentElement.querySelector('.pagination, .pager, [rel="next"]');
            const tocComplete = document.readyState === 'complete' && !!table &&
                tables.size <= 1 && !pagination && rows.length === items.length;
            const taxonomy = {genres:null,tags:null};
            const taxRoot = document.querySelector('#Info') || document.querySelector('.book-info') || document.querySelector('dl.info');
            const kind = s => {
                const label = s.replace(/\s+/g,' ').trim().toLowerCase().replace(/[:\s]+$/g,'').replace(/ё/g,'е');
                if (['жанр','жанры','genre','genres'].includes(label)) return 'genres';
                if (['тег','теги','тэг','тэги','tag','tags'].includes(label)) return 'tags';
                return null;
            };
            const terms = node => {
                const links = Array.from(node.querySelectorAll('a'));
                const values = links.length ? links.map(a=>a.textContent) : (node.textContent||'').split(/[,;\n]+/);
                const seen = new Set(), out = [];
                for(const value of values) {
                    const clean = (value||'').replace(/\s+/g,' ').replace(/^[\s,;:]+|[\s,;:]+$/g,'');
                    const key = clean.toLowerCase();
                    if(clean && !seen.has(key)) {seen.add(key);out.push(clean);}
                }
                return out;
            };
            if(taxRoot) {
                for(const dt of taxRoot.querySelectorAll('dt')) {
                    const k = kind(dt.textContent||'');
                    let dd = dt.nextElementSibling;
                    while(dd && dd.tagName!=='DD') dd=dd.nextElementSibling;
                    if(k && dd) taxonomy[k]=terms(dd);
                }
                for(const p of taxRoot.querySelectorAll('p')) {
                    const h=p.querySelector('strong');
                    const k=h && kind(h.textContent||'');
                    if(k && taxonomy[k]===null) taxonomy[k]=terms(p.querySelector('em')||p);
                }
                for(const [k,selector] of [['genres',".book-genres,.genres,[data-field='genres']"],['tags',".book-tags,.tags,[data-field='tags']"]]) {
                    const node=taxRoot.querySelector(selector);
                    if(taxonomy[k]===null && node) taxonomy[k]=terms(node);
                }
            }
            return {siteStatus, coverUrl, bookmarkCount, items, bookDetected, rowCount:rows.length,tocComplete,...taxonomy};
        }"####;

/// Read stable, complete TOC evidence without modifying the cached database.
pub fn read_toc(
    page: &mut impl RulatePage,
    clock: &mut impl PublishClock,
    scope: &SyncScope,
    now: NaiveDateTime,
) -> Result<Value> {
    if clock.stopped() {
        return Err("TOC sync stopped".into());
    }
    let url = b::book_url(scope.book);
    authorized(page, scope, &url)?;
    if !clock.wait(1.5) || clock.stopped() {
        return Err("TOC sync stopped".into());
    }
    let first = evaluate(page, SNAPSHOT, Value::Null)?;
    if !clock.wait(0.35) || clock.stopped() {
        return Err("TOC sync stopped".into());
    }
    let second = evaluate(page, SNAPSHOT, Value::Null)?;
    if first["items"] != second["items"]
        || first["rowCount"] != second["rowCount"]
        || first["tocComplete"] != true
        || second["tocComplete"] != true
        || b::bare_url(&b::current_url(page)?) != url
    {
        return Err("Rulate TOC has not stabilized; cached data retained".into());
    }
    Ok(normalize(&second, scope.book, now)?)
}

pub fn sync_toc(
    store: &mut ProjectStore,
    page: &mut impl RulatePage,
    clock: &mut impl PublishClock,
    scope: &SyncScope,
    now: NaiveDateTime,
    allow_removed: bool,
) -> Result<Value> {
    let normalized = read_toc(page, clock, scope, now)?;
    if clock.stopped() {
        return Err("TOC sync stopped".into());
    }
    store.apply_rulate_snapshot(scope, &normalized, allow_removed)
}
