//! Python-compatible Unicode whitespace used by document and translation code.
pub(crate) fn py_space(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}
pub(crate) fn trim(s: &str) -> &str {
    s.trim_matches(py_space)
}
