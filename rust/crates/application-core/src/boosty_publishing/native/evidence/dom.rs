//! Read-only DOM queries. No guessed owner link, whole-body title or date fallback.
pub(super) const OWNER: &str = r#"
const visible=e=>e.getClientRects().length&&getComputedStyle(e).visibility==='visible';
const nodes=[...document.querySelectorAll(arguments[0])].filter(visible);
const owner=nodes.length===1&&nodes[0].matches('a[href]') ? nodes[0].href : null;
return {url:location.href,owner};
"#;
pub(super) const SUBMIT: &str = r#"
const visible=e=>e.getClientRects().length&&getComputedStyle(e).visibility==='visible';
const nodes=[...document.querySelectorAll(arguments[0])].filter(visible);
if(nodes.length!==1) return null;
const el=nodes[0];
return el.matches('button,[role=button],input[type=submit]')&&!el.disabled&&
 el.getAttribute('aria-disabled')!=='true' ? el : null;
"#;
pub(super) const ALERT: &str = r#"
return [...document.querySelectorAll('[role=alert]')].some(e=>
 e.getClientRects().length&&getComputedStyle(e).visibility==='visible'&&e.innerText.trim());
"#;
pub(super) const POST: &str = r#"
const [rootSel,titleSel,dateSel]=arguments;
const visible=e=>e.getClientRects().length&&getComputedStyle(e).visibility==='visible';
const alert=[...document.querySelectorAll('[role=alert]')].some(e=>visible(e)&&e.innerText.trim());
const roots=[...document.querySelectorAll(rootSel)].filter(visible);
const one=(root,sel)=>{
 const found=[...root.querySelectorAll(sel)].filter(visible);
 return found.length===1 ? found[0].innerText.trim() : null;
};
const root=roots.length===1 ? roots[0] : null;
return {url:location.href,alert,title:root?one(root,titleSel):null,schedule:root?one(root,dateSel):null};
"#;
