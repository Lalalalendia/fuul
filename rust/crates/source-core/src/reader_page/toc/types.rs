#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ReaderPage {
    pub title: String,
    pub text: String,
    pub warning: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TocEntry {
    pub title: String,
    pub url: String,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TocError {
    Unsupported,
    Verification,
    Empty,
    ForeignChapter,
    ConflictingTitle,
    Limit,
}

pub(super) fn digits(value: &str) -> bool {
    !value.is_empty() && value.len() <= 20 && value.bytes().all(|b| b.is_ascii_digit())
}
pub(super) fn slug(value: &str) -> bool {
    !value.is_empty()
        && value.len() <= 128
        && value
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_'))
}
