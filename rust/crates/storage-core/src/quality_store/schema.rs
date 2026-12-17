//! Current schema copied from Python TranslationQualityStore._create_schema.
//! Earlier schemas must pass a separate reviewed migration; never drop data.
use crate::Result;
use rusqlite::Connection;

const TABLES: &str = r#"
CREATE TABLE IF NOT EXISTS source_documents (
document_id TEXT PRIMARY KEY,
original_path TEXT NOT NULL,
source_hash TEXT NOT NULL,
source_content TEXT NOT NULL,
created_at REAL NOT NULL,
UNIQUE (original_path, source_hash)
);

CREATE TABLE IF NOT EXISTS source_units (
source_unit_id TEXT PRIMARY KEY,
document_id TEXT NOT NULL,
unit_index INTEGER NOT NULL,
raw_unit_id TEXT,
translation_order INTEGER,
text_node_index INTEGER NOT NULL,
piece_index INTEGER NOT NULL,
char_start INTEGER NOT NULL,
char_end INTEGER NOT NULL,
dom_path TEXT,
source_text TEXT NOT NULL,
source_text_hash TEXT NOT NULL,
unit_kind TEXT NOT NULL DEFAULT 'CONTENT',
classification_reason TEXT,
classification_confidence REAL,
created_at REAL NOT NULL,
UNIQUE (document_id, unit_index),
FOREIGN KEY (document_id) REFERENCES source_documents (document_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS translation_revisions (
revision_id INTEGER PRIMARY KEY AUTOINCREMENT,
document_id TEXT NOT NULL,
version_suffix TEXT NOT NULL,
translation_hash TEXT NOT NULL,
translated_content TEXT NOT NULL,
provider_id TEXT,
quality_status TEXT NOT NULL DEFAULT 'pending',
created_at REAL NOT NULL,
UNIQUE (document_id, version_suffix, translation_hash),
FOREIGN KEY (document_id) REFERENCES source_documents (document_id)
);

CREATE TABLE IF NOT EXISTS quality_findings (
finding_id INTEGER PRIMARY KEY AUTOINCREMENT,
revision_id INTEGER NOT NULL,
source_unit_id TEXT,
check_code TEXT NOT NULL,
severity TEXT NOT NULL,
message TEXT NOT NULL,
evidence_json TEXT,
created_at REAL NOT NULL,
resolved_at REAL,
FOREIGN KEY (revision_id) REFERENCES translation_revisions (revision_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS translation_provenance (
revision_id INTEGER NOT NULL,
source_unit_id TEXT NOT NULL,
target_slot_id TEXT NOT NULL,
translated_text TEXT NOT NULL,
created_at REAL NOT NULL,
PRIMARY KEY (revision_id, source_unit_id),
UNIQUE (revision_id, target_slot_id),
FOREIGN KEY (revision_id) REFERENCES translation_revisions (revision_id) ON DELETE CASCADE,
FOREIGN KEY (source_unit_id) REFERENCES source_units (source_unit_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS translation_alignment_edges (
alignment_id INTEGER PRIMARY KEY AUTOINCREMENT,
revision_id INTEGER NOT NULL,
source_unit_id TEXT NOT NULL,
target_fragment_id TEXT NOT NULL,
target_slot_id TEXT NOT NULL,
translated_text TEXT NOT NULL,
alignment_kind TEXT NOT NULL,
origin TEXT NOT NULL,
source_hash_short TEXT,
target_dom_path TEXT,
part_index INTEGER NOT NULL DEFAULT 0,
metadata_json TEXT,
created_at REAL NOT NULL,
UNIQUE (revision_id, source_unit_id, target_fragment_id),
FOREIGN KEY (revision_id) REFERENCES translation_revisions (revision_id) ON DELETE CASCADE,
FOREIGN KEY (source_unit_id) REFERENCES source_units (source_unit_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS revision_repairs (
repair_id INTEGER PRIMARY KEY AUTOINCREMENT,
source_revision_id INTEGER NOT NULL,
result_revision_id INTEGER NOT NULL,
source_unit_ids_json TEXT NOT NULL,
target_slot_ids_json TEXT NOT NULL,
verification_status TEXT NOT NULL DEFAULT 'verified',
verification_json TEXT,
created_at REAL NOT NULL,
UNIQUE (source_revision_id, result_revision_id),
FOREIGN KEY (source_revision_id) REFERENCES translation_revisions (revision_id) ON DELETE CASCADE,
FOREIGN KEY (result_revision_id) REFERENCES translation_revisions (revision_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS repair_candidates (
candidate_id INTEGER PRIMARY KEY AUTOINCREMENT,
draft_revision_id INTEGER NOT NULL,
candidate_hash TEXT NOT NULL,
candidate_content TEXT NOT NULL,
candidate_provenance_json TEXT NOT NULL,
source_unit_ids_json TEXT NOT NULL,
target_slot_ids_json TEXT NOT NULL,
finding_keys_json TEXT NOT NULL,
verification_status TEXT NOT NULL DEFAULT 'pending',
verification_json TEXT,
error TEXT,
created_at REAL NOT NULL,
updated_at REAL NOT NULL,
UNIQUE (draft_revision_id, candidate_hash),
FOREIGN KEY (draft_revision_id) REFERENCES translation_revisions (revision_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS alignment_review_overrides (
override_id INTEGER PRIMARY KEY AUTOINCREMENT,
revision_id INTEGER NOT NULL,
source_unit_id TEXT NOT NULL,
target_fragment_id TEXT NOT NULL,
action TEXT NOT NULL CHECK (action IN ('add', 'remove')),
created_at REAL NOT NULL,
updated_at REAL NOT NULL,
UNIQUE (revision_id, source_unit_id, target_fragment_id),
FOREIGN KEY (revision_id) REFERENCES translation_revisions (revision_id) ON DELETE CASCADE,
FOREIGN KEY (source_unit_id) REFERENCES source_units (source_unit_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS project_term_form_memory (
term_form_id INTEGER PRIMARY KEY AUTOINCREMENT,
source_term TEXT NOT NULL,
source_term_key TEXT NOT NULL,
canonical_target TEXT NOT NULL,
canonical_target_key TEXT NOT NULL,
target_form TEXT NOT NULL,
target_form_key TEXT NOT NULL,
decision TEXT NOT NULL CHECK (decision IN ('accepted', 'rejected')),
created_at REAL NOT NULL,
updated_at REAL NOT NULL,
UNIQUE (source_term_key, canonical_target_key, target_form_key)
);

CREATE TABLE IF NOT EXISTS post_review_cache (
project_source_id INTEGER NOT NULL,
chapter_index INTEGER NOT NULL,
layer TEXT NOT NULL,
fingerprint TEXT NOT NULL,
model_id TEXT NOT NULL DEFAULT '',
result_json TEXT NOT NULL,
created_at REAL NOT NULL,
PRIMARY KEY (project_source_id, chapter_index, layer)
);
"#;

const INDEXES: &str = r#"
CREATE INDEX IF NOT EXISTS idx_quality_source_path ON source_documents (original_path);
CREATE INDEX IF NOT EXISTS idx_quality_source_unit_document ON source_units (document_id, unit_index);
CREATE INDEX IF NOT EXISTS idx_quality_revision_document ON translation_revisions (document_id);
CREATE INDEX IF NOT EXISTS idx_quality_finding_revision ON quality_findings (revision_id);
CREATE INDEX IF NOT EXISTS idx_quality_provenance_revision ON translation_provenance (revision_id);
CREATE INDEX IF NOT EXISTS idx_quality_alignment_revision ON translation_alignment_edges (revision_id);
CREATE INDEX IF NOT EXISTS idx_quality_alignment_source ON translation_alignment_edges (source_unit_id);
CREATE INDEX IF NOT EXISTS idx_quality_alignment_target ON translation_alignment_edges (revision_id, target_slot_id);
CREATE INDEX IF NOT EXISTS idx_quality_repair_source ON revision_repairs (source_revision_id);
CREATE INDEX IF NOT EXISTS idx_quality_repair_result ON revision_repairs (result_revision_id);
CREATE INDEX IF NOT EXISTS idx_quality_repair_candidate_draft ON repair_candidates (draft_revision_id);
CREATE INDEX IF NOT EXISTS idx_quality_repair_candidate_status ON repair_candidates (verification_status, updated_at);
CREATE INDEX IF NOT EXISTS idx_quality_alignment_review_revision ON alignment_review_overrides (revision_id, source_unit_id);
CREATE INDEX IF NOT EXISTS idx_quality_term_form_lookup ON project_term_form_memory (source_term_key, canonical_target_key, decision);
CREATE INDEX IF NOT EXISTS idx_quality_post_review_layer ON post_review_cache (layer, project_source_id, chapter_index);
"#;

pub(super) fn initialize(conn: &mut Connection, existing: Option<&std::path::Path>) -> Result<()> {
    if let Some(path) = existing {
        crate::snapshot::backup_for_missing_ddl(path, conn, &[TABLES, INDEXES])?;
    }
    let tx = conn.transaction()?;
    tx.execute_batch(TABLES)?;
    // Refuse to silently operate on older partially populated schemas.
    tx.prepare("SELECT raw_unit_id,translation_order,dom_path,unit_kind,classification_reason,classification_confidence FROM source_units LIMIT 0")?;
    tx.prepare("SELECT metadata_json FROM translation_alignment_edges LIMIT 0")?;
    tx.prepare("SELECT verification_status,verification_json FROM revision_repairs LIMIT 0")?;
    tx.execute_batch(INDEXES)?;
    tx.commit()?;
    Ok(())
}
