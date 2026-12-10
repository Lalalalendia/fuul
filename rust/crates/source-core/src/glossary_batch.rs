//! Original glossary processor response preparation and cross-chapter evidence.
mod evidence;
mod reply;

pub use evidence::merge_occurrences;
pub use reply::decode_reply;

use crate::html_dom::Fragment;

/// The original processor sends body visible text, separately per chapter.
/// For a fragment without a body it sends the original HTML verbatim.
pub fn visible_source(raw: &str) -> String {
    let tree = Fragment::new(raw);
    tree.first(tree.root(), &["body"])
        .map_or_else(|| raw.to_owned(), |body| tree.text(body, "\n"))
}
