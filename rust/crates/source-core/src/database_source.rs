//! Shared byte-exact database source XHTML identity (reader and writer).
fn escape(text: &str) -> String {
    text.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
}

/// Byte-exact equivalent of the original Python source_text_to_xhtml.
pub fn xhtml(title: &str, text: &str) -> String {
    let title = escape(title);
    let body = text
        .replace("\r\n", "\n")
        .replace('\r', "\n")
        .split('\n')
        .map(|line| {
            if line.is_empty() {
                "<p><br/></p>".to_owned()
            } else {
                format!("<p>{}</p>", escape(line))
            }
        })
        .collect::<Vec<_>>()
        .join("\n");
    format!("<?xml version=\"1.0\" encoding=\"utf-8\"?>\n<html xmlns=\"http://www.w3.org/1999/xhtml\">\n<head><title>{title}</title></head>\n<body><h1>{title}</h1>\n{body}</body>\n</html>")
}

