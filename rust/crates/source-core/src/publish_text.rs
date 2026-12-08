//! Pure translation publication preparation. No remote writes.
//! HTML tokenizer plus a small fragment tree for original heading/body contracts.
//! No browser repair or sanitizer; callers must retain existing publish policies.
use crate::{book_text::{Result,trim,lf},chapter_numbers::{clean_title_shell,extract_chapter_number_smart,russian_prefix_span,parse_digits},ready_translation::text_to_html,txt_structure::lines};
use html5gum::{DefaultEmitter,Token,Tokenizer};
use regex::Regex;
use serde_json::{Value,json};
use std::{collections::BTreeMap,sync::OnceLock};
use unicode_normalization::UnicodeNormalization;

pub fn normalize_title(value:&str,expected:Option<i64>)->Result<String>{
    static START:OnceLock<Regex>=OnceLock::new();static DIGIT:OnceLock<Regex>=OnceLock::new();
    let s=clean_title_shell(value);
    let Some(m)=START.get_or_init(||Regex::new(r"(?i)^\s*(?:глава|chapter|ch)\b\s*(.*)$").unwrap()).captures(&s) else{return Ok(s);};
    let rest=m.get(1).unwrap().as_str();
    let (found,end)=if let Some(d)=DIGIT.get_or_init(||Regex::new(r"^\s*[._\-№#]*0*(\d+)\b").unwrap()).captures(rest){
        (Some(parse_digits(d.get(1).unwrap().as_str())?),d.get(0).unwrap().end())
    }else{russian_prefix_span(rest)?};
    let Some(found)=found else{return Ok(s);};
    let number=expected.filter(|n|*n>0).unwrap_or(found);
    let tail=trim(rest[end..].trim_start_matches(|c:char|c.is_whitespace()||matches!(c,'.'|':'|'：'|'-'|'—'|'–')));
    Ok(if tail.is_empty(){format!("Глава {number}")}else{format!("Глава {number}. {tail}")})
}
#[derive(Debug)]
enum Kind{Root,Tag(String,BTreeMap<String,String>,bool),Text(String),Comment(String),Doctype(String)}
#[derive(Debug)]
struct Node{kind:Kind,parent:Option<usize>,children:Vec<usize>,removed:bool}
struct Fragment{nodes:Vec<Node>}
fn name(kind:&Kind)->&str{if let Kind::Tag(n,_,_)=kind{n}else{""}}
fn void(n:&str)->bool{matches!(n,"area"|"base"|"br"|"col"|"embed"|"hr"|"img"|"input"|"link"|"meta"|"param"|"source"|"track"|"wbr")}
fn escape(s:&str)->String{s.replace('&',"&amp;").replace('<',"&lt;").replace('>',"&gt;")}
fn attribute(s:&str)->String{
    let s=escape(s);
    if s.contains('"')&&!s.contains('\''){format!("'{s}'")}else{format!("\"{}\"",s.replace('"',"&quot;"))}
}
impl Fragment{
    fn new(raw:&str)->Self{
        let mut f=Self{nodes:vec![Node{kind:Kind::Root,parent:None,children:Vec::new(),removed:false}]};
        let mut stack=vec![0];
        let mut emitter=DefaultEmitter::default();emitter.naively_switch_states(true);
        for t in Tokenizer::new_with_emitter(raw,emitter).flatten(){
            let parent=*stack.last().unwrap();
            match t{
                Token::StartTag(t)=>{
                    let n=String::from_utf8_lossy(&t.name).into_owned();
                    let empty=void(&n);let self_closing=t.self_closing;
                    let attrs=t.attributes.into_iter().map(|(k,v)|{
                        let key=String::from_utf8_lossy(&k).into_owned();let mut value=String::from_utf8_lossy(&v).into_owned();
                        if matches!(key.as_str(),"class"|"rel"|"rev"|"headers"|"accept-charset"|"accesskey"|"sandbox"){value=value.split_whitespace().collect::<Vec<_>>().join(" ");}
                        (key,value)
                    }).collect();
                    let id=f.push(parent,Kind::Tag(n,attrs,empty));
                    if !empty&&!self_closing{stack.push(id);}
                },
                Token::EndTag(t)=>{
                    let n=String::from_utf8_lossy(&t.name);
                    if let Some(i)=stack.iter().rposition(|id|name(&f.nodes[*id].kind)==n.as_ref()){if i>0{stack.truncate(i);}}
                },
                Token::String(s)=>{
                    let mut s=String::from_utf8_lossy(&s).into_owned();
                    if !s.is_empty()&&s.chars().all(|c|matches!(c,' '|'\t'|'\n'|'\r'|'\u{c}'))&&!stack.iter().any(|id|matches!(name(&f.nodes[*id].kind),"pre"|"textarea")){s=if s.contains('\n'){"\n".into()}else{" ".into()};}
                    if !s.is_empty(){f.push(parent,Kind::Text(s));}
                },
                Token::Comment(s)=>{f.push(parent,Kind::Comment(String::from_utf8_lossy(&s).into_owned()));},
                Token::Doctype(d)=>{f.push(parent,Kind::Doctype(String::from_utf8_lossy(&d.name).into_owned()));},
                _=>{}
            }
        }
        f
    }
    fn push(&mut self,parent:usize,kind:Kind)->usize{
        let i=self.nodes.len();self.nodes.push(Node{kind,parent:Some(parent),children:Vec::new(),removed:false});self.nodes[parent].children.push(i);i
    }
    fn in_tree(&self,id:usize,root:usize)->bool{
        let mut current=Some(id);
        while let Some(i)=current{
            if self.nodes[i].removed{return false;}
            if i==root{return true;}
            current=self.nodes[i].parent;
        }false
    }
    fn first(&self,root:usize,names:&[&str])->Option<usize>{
        (root+1..self.nodes.len()).find(|&id|names.contains(&name(&self.nodes[id].kind))&&self.in_tree(id,root))
    }
    fn root(&self)->usize{self.first(0,&["body"]).unwrap_or(0)}
    fn strings(&self,root:usize,out:&mut Vec<String>){
        let node=&self.nodes[root];if node.removed{return;}
        match &node.kind{
            Kind::Text(s)=>{let s=trim(s);if !s.is_empty(){out.push(s.to_owned());}},
            Kind::Tag(n,_,_) if matches!(n.as_str(),"script"|"style"|"template"|"rt"|"rp")=>{},
            Kind::Root|Kind::Tag(_,_,_)=>{for &child in &node.children{self.strings(child,out);}},
            _=>{}
        }
    }
    fn text(&self,root:usize,sep:&str)->String{let mut out=Vec::new();self.strings(root,&mut out);out.join(sep)}
    fn render(&self,id:usize,out:&mut String,raw:bool){
        let node=&self.nodes[id];if node.removed{return;}
        match &node.kind{
            Kind::Root=>{for &c in &node.children{self.render(c,out,false);}},
            Kind::Text(s)=>{if raw{out.push_str(s);}else{out.push_str(&escape(s));}},
            Kind::Comment(s)=>out.push_str(&format!("<!--{s}-->")),
            Kind::Doctype(s)=>out.push_str(&format!("<!DOCTYPE {s}>\n")),
            Kind::Tag(n,attrs,empty)=>{
                out.push('<');out.push_str(n);
                for (k,v) in attrs{out.push(' ');out.push_str(k);out.push('=');out.push_str(&attribute(v));}
                if *empty{out.push_str("/>");return;}
                out.push('>');for &c in &node.children{self.render(c,out,matches!(n.as_str(),"script"|"style"));}
                out.push_str("</");out.push_str(n);out.push('>');
            }
        }
    }
    fn body(&self,root:usize)->String{
        let mut out=String::new();
        // BeautifulSoup's original publisher joins str(node) for direct children:
        // Comment/Doctype are NavigableString here, while nested comments retain markup.
        for &id in &self.nodes[root].children{
            if self.nodes[id].removed{continue;}
            match &self.nodes[id].kind{
                Kind::Comment(s)|Kind::Doctype(s)=>out.push_str(s),
                _=>self.render(id,&mut out,false)
            }
        }
        trim(&out).to_owned()
    }
    fn html(&self)->String{let mut out=String::new();self.render(0,&mut out,false);out}
}
const HEADINGS:&[&str]=&["h1","h2","h3","h4","h5","h6"];
pub fn extract_title_body(index:i64,html:&str,plain:&str)->Result<(String,String)>{
    if !trim(html).is_empty(){
        let mut f=Fragment::new(html);let root=f.root();
        if let Some(h)=f.first(root,HEADINGS){
            let title=f.text(h," ");
            if !title.is_empty(){f.nodes[h].removed=true;let body=f.body(root);return Ok((title,if body.is_empty(){text_to_html(plain)}else{body}));}
        }
        if let Some(p)=f.first(root,&["p"]){
            let title=f.text(p," ");
            if extract_chapter_number_smart(&title)?.is_some(){f.nodes[p].removed=true;let body=f.body(root);return Ok((title,if body.is_empty(){text_to_html(plain)}else{body}));}
        }
    }
    let ls=lines(plain).into_iter().map(trim).filter(|s|!s.is_empty()).collect::<Vec<_>>();
    if let Some(first)=ls.first(){if extract_chapter_number_smart(first)?.is_some(){return Ok((first.to_string(),text_to_html(&ls[1..].join("\n"))));}}
    Ok((format!("Глава {index}"),if trim(html).is_empty(){text_to_html(plain)}else{trim(html).to_owned()}))
}
fn field<'a>(v:&'a Value,k:&str)->&'a str{v[k].as_str().unwrap_or("")}
pub fn prepare(row:&Value)->Result<Value>{
    let index=row["chapter_index"].as_i64().unwrap_or(0);
    let plain=field(row,"translated_text");
    let (title,html)=extract_title_body(index,field(row,"translated_html"),plain)?;
    let title=normalize_title(&title,extract_chapter_number_smart(field(row,"chapter_title"))?)?;
    Ok(json!({"num":index,"title":title,"text":plain,"html":html,"rulate_chapter_id":row["rulate_chapter_id"].as_i64().unwrap_or(0).max(0)}))
}
fn title_key(s:&str)->String{s.nfkc().flat_map(char::to_lowercase).map(|c|if c=='ё'{'е'}else{c}).filter(|c|c.is_alphanumeric()).collect()}
pub fn remove_duplicate(html:&str)->(String,String,bool){
    if trim(html).is_empty(){return (html.to_owned(),String::new(),false);}
    let mut f=Fragment::new(html);let root=f.root();
    if let Some(h)=f.first(root,HEADINGS){
        let key=title_key(&f.text(h," "));
        if !key.is_empty(){
            let candidate=(h+1..f.nodes.len()).find(|&id|{
                matches!(name(&f.nodes[id].kind),"p"|"h1"|"h2"|"h3"|"h4"|"h5"|"h6"|"li"|"blockquote")&&!f.in_tree(id,h)&&!f.text(id," ").is_empty()
            });
            if let Some(c)=candidate{if title_key(&f.text(c," "))==key{f.nodes[c].removed=true;return (f.html(),f.text(root,"\n"),true);}}
        }
    }
    (html.to_owned(),f.text(root,"\n"),false)
}
pub fn strip_leading_title(plain:&str,title:&str)->String{
    let normalized=lf(plain);let canonical=|s:&str|s.nfkc().flat_map(char::to_lowercase).collect::<String>().split_whitespace().collect::<Vec<_>>().join(" ");
    let target=canonical(title);if target.is_empty(){return normalized;}
    let mut lines=normalized.split('\n').collect::<Vec<_>>();
    if let Some(i)=lines.iter().position(|s|!trim(s).is_empty()){if canonical(lines[i])==target{lines.remove(i);}}
    trim(&lines.join("\n")).to_owned()
}
