//! Typed local operations; the remote catalog import is explicitly a local snapshot.
use serde::{Deserialize, Serialize};

#[derive(Clone, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct CatalogBook {
    pub book_id: i64,
    pub title: String,
}

#[derive(Deserialize)]
#[serde(tag = "action", rename_all = "snake_case", deny_unknown_fields)]
pub enum Request {
    Status {
        link: Option<i64>,
    },
    AutoPreview {
        link: i64,
    },
    AdPreview {
        link: i64,
        mode: String,
        projects: Vec<i64>,
    },
    AutoSave {
        link: i64,
        expected: String,
        consent: String,
    },
    Initialize {
        consent: String,
    },
    AddLink {
        user_id: i64,
        login: String,
        consent: String,
    },
    ImportCatalog {
        link: i64,
        expected: String,
        books: Vec<CatalogBook>,
        consent: String,
    },
    Exclude {
        link: i64,
        book: i64,
        expected: bool,
        excluded: bool,
        consent: String,
    },
    Match {
        link: i64,
        project: i64,
        book: i64,
        expected: Option<i64>,
        consent: String,
    },
    Unmatch {
        link: i64,
        project: i64,
        expected: i64,
        consent: String,
    },
}
