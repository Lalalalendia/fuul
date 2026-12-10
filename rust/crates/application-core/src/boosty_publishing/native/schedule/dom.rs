//! Scoped DOM observations. Only uniquely identified enabled elements may be clicked.
pub(super) const HEADER: &str = r#"
const [root,sel]=arguments;
const nodes=[...root.querySelectorAll(sel)].filter(e=>e.getClientRects().length&&getComputedStyle(e).visibility==='visible');
if(nodes.length>1) throw Error('ambiguous calendar header');
return nodes.length===1 ? nodes[0].innerText.trim() : null;
"#;
pub(super) const UNIQUE: &str = r#"
const [root,sel]=arguments;
const nodes=[...root.querySelectorAll(sel)].filter(e=>e.getClientRects().length&&
 getComputedStyle(e).visibility==='visible'&&!e.disabled&&e.getAttribute('aria-disabled')!=='true');
return nodes.length===1 ? nodes[0] : null;
"#;
pub(super) const TOGGLE: &str = r#"
const root=arguments[0];
const buttons=[...root.querySelectorAll('button,[role=button]')].filter(e=>
 e.getClientRects().length&&getComputedStyle(e).visibility==='visible'&&!e.disabled&&e.getAttribute('aria-disabled')!=='true');
return buttons.length===1 ? buttons[0] : null;
"#;
pub(super) const DAY: &str = r#"
const [root,labels]=arguments;
const buttons=[...root.querySelectorAll('button,[role=button]')].filter(e=>{
 const label=(e.getAttribute('aria-label')||e.querySelector('abbr')?.getAttribute('aria-label')||'').trim().toLowerCase().replace(/\s+/g,' ');
 return labels.includes(label)&&e.getClientRects().length&&getComputedStyle(e).visibility==='visible'&&
  !e.disabled&&e.getAttribute('aria-disabled')!=='true';
});
return buttons.length===1 ? buttons[0] : null;
"#;
pub(super) const TIME_BOX: &str = r#"
const [root,index]=arguments;
const boxes=[...root.querySelectorAll('[role=listbox],[role=combobox]')].filter(e=>
 e.getClientRects().length&&getComputedStyle(e).visibility==='visible'&&!e.disabled&&e.getAttribute('aria-disabled')!=='true');
return boxes.length===2 ? boxes[index] : null;
"#;
pub(super) const TIME_OPTION: &str = r#"
const [root,box,wanted]=arguments;
if(!root.contains(box)) return null;
const id=box.getAttribute('aria-controls')||box.getAttribute('aria-owns');
const scope=id ? document.getElementById(id) : box;
if(!scope) return null;
const nodes=[...scope.querySelectorAll('[role=option]')].filter(e=>{
 const value=e.innerText.trim();
 return /^[0-9]{1,2}$/.test(value)&&Number(value)===wanted&&e.getClientRects().length&&
  getComputedStyle(e).visibility==='visible'&&!e.disabled&&e.getAttribute('aria-disabled')!=='true';
});
return nodes.length===1 ? nodes[0] : null;
"#;
pub(super) const TIME_VALUE: &str = r#"
const [root,index]=arguments;
const boxes=[...root.querySelectorAll('[role=listbox],[role=combobox]')].filter(e=>
 e.getClientRects().length&&getComputedStyle(e).visibility==='visible');
if(boxes.length!==2) return null;
const box=boxes[index];
if(box.getAttribute('aria-expanded')==='true') return null;
const value=(box.value??box.innerText).trim();
return /^[0-9]{1,2}$/.test(value) ? Number(value) : null;
"#;
pub(super) const APPLY: &str = r#"
const root=arguments[0];
const buttons=[...root.querySelectorAll('button,[role=button]')].filter(e=>
 (e.getAttribute('aria-label')||e.innerText).trim().toLowerCase()==='применить'&&
 e.getClientRects().length&&getComputedStyle(e).visibility==='visible'&&!e.disabled&&e.getAttribute('aria-disabled')!=='true');
return buttons.length===1 ? buttons[0] : null;
"#;
pub(super) const SUMMARY: &str = r#"
const root=arguments[0];
const buttons=[...root.querySelectorAll('button,[role=button]')].filter(e=>
 e.getClientRects().length&&getComputedStyle(e).visibility==='visible');
return buttons.length===1 ? buttons[0].innerText.trim() : null;
"#;
