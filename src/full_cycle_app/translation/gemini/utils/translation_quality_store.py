import hashlib
import re
import json
import os
import sqlite3
from full_cycle_app.common.performance import profiled_sqlite_connect
import time
import unicodedata
from contextlib import closing
from queue import Empty, Full, LifoQueue
from threading import Lock
from .similarity import similarity_ratio
from full_cycle_app.translation.gemini.api.errors import ProvenanceConflictError
from .source_units import build_source_units
from .quality_store.constants import (
    QUALITY_STATUSES,
    FINDING_SEVERITIES,
    REPAIR_CANDIDATE_STATUSES,
    ALIGNMENT_REVIEW_ACTIONS,
    TERM_FORM_DECISIONS,
)
from .quality_store.review_helpers import (
    _normalize_internal_path,
    _sha256_text,
    _build_document_id,
    _normalize_review_text,
    _review_note_allows_inflection,
    _review_is_entity_note,
    _review_word_tokens,
    _review_form_candidate,
    _strict_term_occurrence_count,
    _review_phrase_candidate,
)

class _QualityConnectionLease:
    """Connection proxy that returns a SQLite connection to the bounded pool on close()."""
    def __init__(self, owner, conn: sqlite3.Connection, pooled: bool):
        self._owner = owner
        self._conn = conn
        self._pooled = bool(pooled)
        self._released = False

    def __getattr__(self, name):
        return getattr(self._conn, name)

    def __enter__(self):
        self._conn.__enter__()
        return self

    def __exit__(self, exc_type, exc, tb):
        return self._conn.__exit__(exc_type, exc, tb)

    def close(self) -> None:
        if self._released:
            return
        self._released = True
        self._owner._release_connection(self._conn, self._pooled)


from .quality_store.provenance import ProvenanceOperations
from .quality_store.alignment import AlignmentOperations
from .quality_store.terminology import TerminologyOperations
from .quality_store.findings import FindingsOperations
from .quality_store.reporting import ReportingOperations
from .quality_store.post_review import PostReviewOperations

class TranslationQualityStore(ProvenanceOperations, AlignmentOperations, TerminologyOperations, FindingsOperations, ReportingOperations, PostReviewOperations):
    def __init__(self, project_folder: str):
        # Инициализирует project-local quality DB и bounded reusable connection pool.
        os.makedirs(project_folder, exist_ok=True)
        self.db_path = os.path.join(project_folder, 'translation_quality.sqlite')
        self._pool_max = 6
        self._pool = LifoQueue(maxsize=self._pool_max)
        self._pool_lock = Lock()
        self._connections: set[sqlite3.Connection] = set()
        self._closed = False
        self._create_schema()
    def _new_connection(self) -> sqlite3.Connection:
        conn = profiled_sqlite_connect(self.db_path, timeout=15.0, check_same_thread=False, profile_label='translation_quality')
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA foreign_keys = ON;')
        conn.execute('PRAGMA busy_timeout = 15000;')
        conn.execute('PRAGMA synchronous = NORMAL;')
        return conn
    def _connect(self):
        # Existing callers use contextlib.closing(); the lease transparently returns the DB handle to the pool.
        conn = None
        pooled = False
        try:
            conn = self._pool.get_nowait()
            pooled = True
        except Empty:
            with self._pool_lock:
                if self._closed:
                    raise RuntimeError('TranslationQualityStore закрыт')
                if len(self._connections) < self._pool_max:
                    conn = self._new_connection()
                    self._connections.add(conn)
                    pooled = True
            if conn is None:
                conn = self._new_connection()
        return _QualityConnectionLease(self, conn, pooled)
    def _release_connection(self, conn: sqlite3.Connection, pooled: bool) -> None:
        if not pooled:
            try:
                conn.close()
            except sqlite3.Error:
                pass
            return
        with self._pool_lock:
            closed = self._closed
        if closed:
            try:
                conn.close()
            except sqlite3.Error:
                pass
            with self._pool_lock:
                self._connections.discard(conn)
            return
        try:
            self._pool.put_nowait(conn)
        except Full:
            try:
                conn.close()
            except sqlite3.Error:
                pass
            with self._pool_lock:
                self._connections.discard(conn)
    def close(self) -> None:
        with self._pool_lock:
            if self._closed:
                return
            self._closed = True
            connections = list(self._connections)
            self._connections.clear()
        while True:
            try:
                self._pool.get_nowait()
            except Empty:
                break
        for conn in connections:
            try:
                conn.close()
            except sqlite3.Error:
                pass
    def _create_schema(self) -> None:
        # Создает минимальную durable schema для source snapshots, revisions и QA findings.
        with closing(self._connect()) as conn:
            conn.execute('PRAGMA journal_mode = WAL;')
            conn.execute('PRAGMA synchronous = NORMAL;')
            with conn:
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS source_documents (
                        document_id TEXT PRIMARY KEY,
                        original_path TEXT NOT NULL,
                        source_hash TEXT NOT NULL,
                        source_content TEXT NOT NULL,
                        created_at REAL NOT NULL,
                        UNIQUE (original_path, source_hash)
                    )
                """)
                conn.execute("""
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
                    )
                """)
                conn.execute("""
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
                    )
                """)
                conn.execute("""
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
                    )
                """)
                conn.execute("""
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
                    )
                """)
                conn.execute("""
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
                    )
                """)
                conn.execute("""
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
                    )
                """)
                conn.execute("""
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
                    )
                """)
                conn.execute("""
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
                    )
                """)
                conn.execute("""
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
                    )
                """)
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS post_review_cache (
                        project_source_id INTEGER NOT NULL,
                        chapter_index INTEGER NOT NULL,
                        layer TEXT NOT NULL,
                        fingerprint TEXT NOT NULL,
                        model_id TEXT NOT NULL DEFAULT '',
                        result_json TEXT NOT NULL,
                        created_at REAL NOT NULL,
                        PRIMARY KEY (project_source_id, chapter_index, layer)
                    )
                """)
                source_schema_changed = self._ensure_source_unit_columns(conn)
                self._ensure_alignment_columns(conn)
                self._ensure_repair_columns(conn)
                conn.execute('CREATE INDEX IF NOT EXISTS idx_quality_source_path ON source_documents (original_path)')
                conn.execute('CREATE INDEX IF NOT EXISTS idx_quality_source_unit_document ON source_units (document_id, unit_index)')
                conn.execute('CREATE INDEX IF NOT EXISTS idx_quality_revision_document ON translation_revisions (document_id)')
                conn.execute('CREATE INDEX IF NOT EXISTS idx_quality_finding_revision ON quality_findings (revision_id)')
                conn.execute('CREATE INDEX IF NOT EXISTS idx_quality_provenance_revision ON translation_provenance (revision_id)')
                conn.execute('CREATE INDEX IF NOT EXISTS idx_quality_alignment_revision ON translation_alignment_edges (revision_id)')
                conn.execute('CREATE INDEX IF NOT EXISTS idx_quality_alignment_source ON translation_alignment_edges (source_unit_id)')
                conn.execute('CREATE INDEX IF NOT EXISTS idx_quality_alignment_target ON translation_alignment_edges (revision_id, target_slot_id)')
                conn.execute('CREATE INDEX IF NOT EXISTS idx_quality_repair_source ON revision_repairs (source_revision_id)')
                conn.execute('CREATE INDEX IF NOT EXISTS idx_quality_repair_result ON revision_repairs (result_revision_id)')
                conn.execute('CREATE INDEX IF NOT EXISTS idx_quality_repair_candidate_draft ON repair_candidates (draft_revision_id)')
                conn.execute('CREATE INDEX IF NOT EXISTS idx_quality_repair_candidate_status ON repair_candidates (verification_status, updated_at)')
                conn.execute('CREATE INDEX IF NOT EXISTS idx_quality_alignment_review_revision ON alignment_review_overrides (revision_id, source_unit_id)')
                conn.execute('CREATE INDEX IF NOT EXISTS idx_quality_term_form_lookup ON project_term_form_memory (source_term_key, canonical_target_key, decision)')
                conn.execute('CREATE INDEX IF NOT EXISTS idx_quality_post_review_layer ON post_review_cache (layer, project_source_id, chapter_index)')
                self._backfill_source_units(conn)
                if source_schema_changed:
                    self._refresh_source_unit_metadata(conn)
                self._migrate_legacy_alignment_edges(conn)
    def _ensure_source_unit_columns(self, conn: sqlite3.Connection) -> bool:
        # Добавляет source-policy/alignment metadata существующей quality DB без destructive migration.
        columns = {row['name'] for row in conn.execute('PRAGMA table_info(source_units)').fetchall()}
        definitions = {
            'raw_unit_id': 'TEXT',
            'translation_order': 'INTEGER',
            'dom_path': 'TEXT',
            'unit_kind': "TEXT NOT NULL DEFAULT 'CONTENT'",
            'classification_reason': 'TEXT',
            'classification_confidence': 'REAL',
        }
        changed = False
        for name, sql_type in definitions.items():
            if name not in columns:
                conn.execute(f'ALTER TABLE source_units ADD COLUMN {name} {sql_type}')
                changed = True
        return changed
    def _ensure_alignment_columns(self, conn: sqlite3.Connection) -> None:
        # Добавляет extensible metadata many-to-many alignment table существующей quality DB.
        columns = {row['name'] for row in conn.execute('PRAGMA table_info(translation_alignment_edges)').fetchall()}
        if 'metadata_json' not in columns:
            conn.execute('ALTER TABLE translation_alignment_edges ADD COLUMN metadata_json TEXT')
    def _ensure_repair_columns(self, conn: sqlite3.Connection) -> None:
        # Добавляет scoped verification metadata существующим repair links без destructive migration.
        columns = {row['name'] for row in conn.execute('PRAGMA table_info(revision_repairs)').fetchall()}
        if 'verification_status' not in columns:
            conn.execute("ALTER TABLE revision_repairs ADD COLUMN verification_status TEXT NOT NULL DEFAULT 'verified'")
        if 'verification_json' not in columns:
            conn.execute('ALTER TABLE revision_repairs ADD COLUMN verification_json TEXT')
    def _migrate_legacy_alignment_edges(self, conn: sqlite3.Connection) -> None:
        # Материализует старую one-to-one provenance как LEGACY edges без изменения historical revisions.
        rows = conn.execute(
            """SELECT p.revision_id, p.source_unit_id, p.target_slot_id, p.translated_text, p.created_at,
                      substr(u.source_text_hash, 1, 12) AS source_hash_short
               FROM translation_provenance p
               JOIN source_units u ON u.source_unit_id = p.source_unit_id
               WHERE NOT EXISTS (
                   SELECT 1 FROM translation_alignment_edges e WHERE e.revision_id = p.revision_id
               )
               ORDER BY p.revision_id, u.unit_index"""
        ).fetchall()
        migrated = []
        for row in rows:
            fragment_hash = hashlib.sha256(f"{row['revision_id']}\0{row['target_slot_id']}".encode('utf-8')).hexdigest()[:16]
            migrated.append((
                row['revision_id'], row['source_unit_id'], f'TFR_LEGACY_{fragment_hash}', row['target_slot_id'],
                row['translated_text'], 'LEGACY', 'legacy_migration', row['source_hash_short'], '', 0,
                json.dumps({'migrated_from': 'translation_provenance'}, ensure_ascii=False, sort_keys=True), row['created_at'],
            ))
        if migrated:
            conn.executemany(
                """INSERT OR IGNORE INTO translation_alignment_edges
                   (revision_id, source_unit_id, target_fragment_id, target_slot_id, translated_text,
                    alignment_kind, origin, source_hash_short, target_dom_path, part_index, metadata_json, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                migrated,
            )
    def _source_unit_row(self, unit: dict, document_id: str, created_at: float) -> tuple:
        # Нормализует одну source unit в полный INSERT row текущей schema.
        return (
            unit['source_unit_id'], document_id, unit['unit_index'], unit.get('raw_unit_id'), unit.get('translation_order'),
            unit['text_node_index'], unit['piece_index'], unit['char_start'], unit['char_end'], unit.get('dom_path'),
            unit['source_text'], unit['source_text_hash'], unit['unit_kind'], unit['classification_reason'],
            unit.get('classification_confidence'), created_at,
        )
    def _refresh_source_unit_metadata(self, conn: sqlite3.Connection) -> None:
        # Пересчитывает изменяемую policy/DOM metadata поверх неизменных raw source-unit IDs.
        documents = conn.execute('SELECT document_id, original_path, source_content FROM source_documents').fetchall()
        for document in documents:
            units = build_source_units(document['document_id'], document['source_content'], current_chapter_path=document['original_path'])
            conn.executemany(
                '''UPDATE source_units
                   SET raw_unit_id = ?, translation_order = ?, dom_path = ?, unit_kind = ?,
                       classification_reason = ?, classification_confidence = ?
                   WHERE source_unit_id = ?''',
                [
                    (unit.get('raw_unit_id'), unit.get('translation_order'), unit.get('dom_path'), unit['unit_kind'],
                     unit['classification_reason'], unit.get('classification_confidence'), unit['source_unit_id'])
                    for unit in units
                ],
            )
    def _backfill_source_units(self, conn: sqlite3.Connection) -> None:
        # Достраивает canonical source units для source snapshots, записанных PR1 до появления source_units.
        rows = conn.execute(
            """
            SELECT d.document_id, d.original_path, d.source_content
            FROM source_documents d
            WHERE NOT EXISTS (SELECT 1 FROM source_units u WHERE u.document_id = d.document_id)
            """
        ).fetchall()
        created_at = time.time()
        for row in rows:
            units = build_source_units(row['document_id'], row['source_content'], current_chapter_path=row['original_path'])
            conn.executemany(
                """
                INSERT OR IGNORE INTO source_units
                (source_unit_id, document_id, unit_index, raw_unit_id, translation_order, text_node_index, piece_index, char_start, char_end, dom_path, source_text, source_text_hash, unit_kind, classification_reason, classification_confidence, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [self._source_unit_row(unit, row['document_id'], created_at) for unit in units]
            )






