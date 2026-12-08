from __future__ import annotations

from full_cycle_app.translation.gemini.api.errors import ProvenanceConflictError
from .constants import QUALITY_STATUSES
from .review_helpers import _build_document_id
from .review_helpers import _normalize_internal_path
from .review_helpers import _sha256_text
from ..source_units import build_source_units
from contextlib import closing
import json
import sqlite3
import time


class ProvenanceOperations:
    def get_or_register_source_snapshot(self, original_path: str, source_content: str) -> tuple[str, list[dict]]:
        # Returns canonical source units from SQLite when possible and parses exact source HTML only on the first registration.
        normalized_path = _normalize_internal_path(original_path)
        source_hash = _sha256_text(source_content)
        document_id = _build_document_id(normalized_path, source_hash)
        with closing(self._connect()) as conn:
            rows = conn.execute(
                'SELECT * FROM source_units WHERE document_id = ? ORDER BY unit_index',
                (document_id,),
            ).fetchall()
            if rows:
                return document_id, [dict(row) for row in rows]
            created_at = time.time()
            units = build_source_units(document_id, source_content, current_chapter_path=normalized_path)
            with conn:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO source_documents
                    (document_id, original_path, source_hash, source_content, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (document_id, normalized_path, source_hash, source_content, created_at),
                )
                conn.executemany(
                    """
                    INSERT OR IGNORE INTO source_units
                    (source_unit_id, document_id, unit_index, raw_unit_id, translation_order, text_node_index, piece_index, char_start, char_end, dom_path, source_text, source_text_hash, unit_kind, classification_reason, classification_confidence, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [self._source_unit_row(unit, document_id, created_at) for unit in units],
                )
            stored = conn.execute(
                'SELECT * FROM source_units WHERE document_id = ? ORDER BY unit_index',
                (document_id,),
            ).fetchall()
            return document_id, [dict(row) for row in stored]


    def register_source_document(self, original_path: str, source_content: str) -> str:
        # Preserves the public registration API while delegating to the reusable source snapshot path.
        document_id, _ = self.get_or_register_source_snapshot(original_path, source_content)
        return document_id


    def record_translation(self, original_path: str, source_content: str, translated_content: str, version_suffix: str, provider_id: str | None = None, document_id: str | None = None) -> int:
        # Идемпотентно сохраняет translation revision и переиспользует уже зарегистрированный source document без повторного парсинга.
        return self.record_translation_with_provenance(
            original_path, source_content, translated_content, version_suffix,
            provider_id=provider_id, document_id=document_id,
        )


    def record_translation_with_provenance(self, original_path: str, source_content: str, translated_content: str, version_suffix: str, provider_id: str | None = None, document_id: str | None = None, provenance: list[dict] | None = None, quality_status: str = 'pending') -> int:
        # Атомарно сохраняет revision, проверенный provenance и начальный quality status в одной SQLite-транзакции.
        if quality_status not in QUALITY_STATUSES:
            raise ValueError(f'Неизвестный quality status: {quality_status}')
        normalized_path = _normalize_internal_path(original_path)
        source_hash = _sha256_text(source_content)
        expected_document_id = _build_document_id(normalized_path, source_hash)
        if document_id is None:
            document_id = self.register_source_document(normalized_path, source_content)
        elif document_id != expected_document_id:
            raise ValueError('Переданный document_id не соответствует exact source path/hash.')
        translation_hash = _sha256_text(translated_content)
        created_at = time.time()
        with closing(self._connect()) as conn:
            with conn:
                insert_cursor = conn.execute(
                    """
                    INSERT OR IGNORE INTO translation_revisions
                    (document_id, version_suffix, translation_hash, translated_content, provider_id, quality_status, created_at)
                    VALUES (?, ?, ?, ?, ?, 'pending', ?)
                    """,
                    (document_id, version_suffix, translation_hash, translated_content, provider_id, created_at)
                )
                row = conn.execute(
                    """
                    SELECT revision_id, quality_status
                    FROM translation_revisions
                    WHERE document_id = ? AND version_suffix = ? AND translation_hash = ?
                    """,
                    (document_id, version_suffix, translation_hash)
                ).fetchone()
                if row is None:
                    raise RuntimeError('Не удалось сохранить translation revision.')
                revision_id = int(row['revision_id'])
                if provenance:
                    self._replace_translation_provenance_conn(conn, revision_id, document_id, provenance)
                if insert_cursor.rowcount == 1 or (row['quality_status'] == 'pending' and quality_status != 'pending'):
                    conn.execute(
                        'UPDATE translation_revisions SET quality_status = ? WHERE revision_id = ?',
                        (quality_status, revision_id),
                    )
        return revision_id


    def list_source_units(self, document_id: str) -> list[dict]:
        # Возвращает canonical source units одного immutable source document в исходном порядке.
        with closing(self._connect()) as conn:
            rows = conn.execute(
                'SELECT * FROM source_units WHERE document_id = ? ORDER BY unit_index',
                (document_id,)
            ).fetchall()
        return [dict(row) for row in rows]


    def list_source_units_for_revision(self, revision_id: int) -> list[dict]:
        # Возвращает canonical source units source-документа указанной translation revision.
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT u.*
                FROM source_units u
                JOIN translation_revisions r ON r.document_id = u.document_id
                WHERE r.revision_id = ?
                ORDER BY u.unit_index
                """,
                (revision_id,)
            ).fetchall()
        return [dict(row) for row in rows]


    def validate_translation_provenance(self, document_id: str, provenance: list[dict]) -> None:
        # Проверяет полный provenance до публикации файла, не создавая translation revision.
        if not provenance:
            return
        with closing(self._connect()) as conn:
            self._prepare_translation_provenance(conn, 0, document_id, provenance)


    def _replace_translation_provenance_conn(self, conn: sqlite3.Connection, revision_id: int, document_id: str, provenance: list[dict]) -> None:
        # Заменяет alignment graph внутри уже открытой транзакции после общей детерминированной проверки.
        normalized_edges, legacy_rows = self._prepare_translation_provenance(conn, revision_id, document_id, provenance)
        conn.execute('DELETE FROM translation_alignment_edges WHERE revision_id = ?', (revision_id,))
        conn.execute('DELETE FROM translation_provenance WHERE revision_id = ?', (revision_id,))
        conn.executemany(
            '''INSERT INTO translation_alignment_edges
               (revision_id, source_unit_id, target_fragment_id, target_slot_id, translated_text, alignment_kind, origin, source_hash_short, target_dom_path, part_index, metadata_json, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
            normalized_edges,
        )
        conn.executemany(
            'INSERT INTO translation_provenance (revision_id, source_unit_id, target_slot_id, translated_text, created_at) VALUES (?, ?, ?, ?, ?)',
            legacy_rows,
        )


    def _prepare_translation_provenance(self, conn: sqlite3.Connection, revision_id: int, document_id: str, provenance: list[dict]) -> tuple[list[tuple], list[tuple]]:
        # Валидирует provenance и строит новые alignment/legacy rows без изменения БД.
        translatable_units = [
            dict(row) for row in conn.execute(
                'SELECT * FROM source_units WHERE document_id = ? AND translation_order IS NOT NULL ORDER BY translation_order, unit_index',
                (document_id,)
            ).fetchall()
        ]
        source_by_id = {unit['source_unit_id']: unit for unit in translatable_units}
        covered_sources = set()
        seen_edges = set()
        target_fragments = {}
        target_slots = {}
        target_slot_fragments = {}
        normalized_edges = []
        created_at = time.time()
        for edge_index, item in enumerate(provenance):
            source_unit_id = item.get('source_unit_id')
            source_unit = source_by_id.get(source_unit_id)
            target_slot_id = item.get('target_slot_id')
            target_fragment_id = item.get('target_fragment_id') or target_slot_id
            translated_text = item.get('translated_text')
            if source_unit is None or not isinstance(target_slot_id, str) or not target_slot_id:
                raise ProvenanceConflictError('Translation provenance содержит чужой source unit или пустой target slot.')
            if not isinstance(target_fragment_id, str) or not target_fragment_id:
                raise ProvenanceConflictError('Translation provenance содержит пустой target fragment id.')
            if item.get('source_text') != source_unit['source_text'] or not isinstance(translated_text, str) or not translated_text.strip():
                raise ProvenanceConflictError(f'Translation provenance не совпадает с immutable source unit: {source_unit_id}.')
            signature = (source_unit_id, target_fragment_id)
            if signature in seen_edges:
                raise ProvenanceConflictError('Translation provenance содержит повторный alignment edge.')
            fragment_signature = (target_slot_id, translated_text)
            previous_fragment = target_fragments.get(target_fragment_id)
            if previous_fragment is not None and previous_fragment != fragment_signature:
                raise ProvenanceConflictError(f'Target fragment {target_fragment_id} имеет противоречивые slot/text данные.')
            previous_slot_text = target_slots.get(target_slot_id)
            if previous_slot_text is not None and previous_slot_text != translated_text:
                raise ProvenanceConflictError(f'Target slot {target_slot_id} имеет противоречивые translated_text значения.')
            previous_slot_fragment = target_slot_fragments.get(target_slot_id)
            if previous_slot_fragment is not None and previous_slot_fragment != target_fragment_id:
                raise ProvenanceConflictError(f'Target slot {target_slot_id} связан с несколькими fragment IDs.')
            seen_edges.add(signature)
            target_fragments[target_fragment_id] = fragment_signature
            target_slots[target_slot_id] = translated_text
            target_slot_fragments[target_slot_id] = target_fragment_id
            covered_sources.add(source_unit_id)
            metadata = {
                'part_count': int(item.get('part_count', 1)),
                'marker_repair': item.get('marker_repair') or {'kind': 'exact', 'changed': False, 'runs': []},
            }
            normalized_edges.append((
                revision_id, source_unit_id, target_fragment_id, target_slot_id, translated_text,
                str(item.get('alignment_kind') or 'EXACT'), str(item.get('origin') or 'translation'),
                item.get('source_hash_short') or source_unit['source_text_hash'][:12],
                str(item.get('target_dom_path') or ''), int(item.get('part_index', edge_index)),
                json.dumps(metadata, ensure_ascii=False, sort_keys=True), created_at,
            ))
        if covered_sources != set(source_by_id):
            missing = sorted(set(source_by_id) - covered_sources)
            raise ProvenanceConflictError(f'Translation provenance неполон; отсутствуют source units: {missing[:8]}.')
        grouped = {}
        for edge in normalized_edges:
            grouped.setdefault(edge[1], []).append(edge)
        legacy_rows = []
        used_slots = set()
        for order_index, unit in enumerate(translatable_units):
            edges = sorted(grouped[unit['source_unit_id']], key=lambda item: (item[9], item[2]))
            preferred_slot = edges[0][3]
            target_slot_id = preferred_slot if preferred_slot not in used_slots else f'TGT_LEGACY_{order_index:06d}'
            used_slots.add(target_slot_id)
            translated_text = ' '.join(dict.fromkeys(edge[4].strip() for edge in edges if edge[4].strip()))
            legacy_rows.append((revision_id, unit['source_unit_id'], target_slot_id, translated_text, created_at))
        return normalized_edges, legacy_rows


    def record_translation_provenance(self, revision_id: int, provenance: list[dict]) -> None:
        # Сохраняет provenance через тот же единый validator, что и атомарный revision commit.
        if not provenance:
            return
        with closing(self._connect()) as conn:
            with conn:
                revision = conn.execute(
                    'SELECT document_id FROM translation_revisions WHERE revision_id = ?',
                    (revision_id,)
                ).fetchone()
                if revision is None:
                    raise KeyError(f'Translation revision не найдена: {revision_id}')
                self._replace_translation_provenance_conn(
                    conn, revision_id, revision['document_id'], provenance,
                )


    def list_translation_provenance(self, revision_id: int) -> list[dict]:
        # Возвращает alignment graph в canonical source order, сохраняя legacy поля semantic/repair API.
        with closing(self._connect()) as conn:
            rows = conn.execute(
                '''SELECT e.revision_id, e.source_unit_id, e.target_fragment_id, e.target_slot_id,
                          e.translated_text, e.alignment_kind, e.origin, e.source_hash_short,
                          e.target_dom_path, e.part_index, e.metadata_json, u.source_text, u.unit_index, u.raw_unit_id,
                          u.translation_order, u.dom_path AS source_dom_path, u.unit_kind,
                          u.classification_reason, u.classification_confidence
                   FROM translation_alignment_edges e
                   JOIN source_units u ON u.source_unit_id = e.source_unit_id
                   WHERE e.revision_id = ?
                   ORDER BY u.unit_index, e.part_index, e.alignment_id''',
                (revision_id,)
            ).fetchall()
            if not rows:
                rows = conn.execute(
                    '''SELECT p.revision_id, p.source_unit_id, p.target_slot_id AS target_fragment_id, p.target_slot_id,
                              p.translated_text, 'LEGACY' AS alignment_kind, 'legacy' AS origin,
                              substr(u.source_text_hash, 1, 12) AS source_hash_short, '' AS target_dom_path,
                              0 AS part_index, NULL AS metadata_json, u.source_text, u.unit_index, u.raw_unit_id, u.translation_order,
                              u.dom_path AS source_dom_path, u.unit_kind, u.classification_reason,
                              u.classification_confidence
                       FROM translation_provenance p
                       JOIN source_units u ON u.source_unit_id = p.source_unit_id
                       WHERE p.revision_id = ?
                       ORDER BY u.unit_index''',
                    (revision_id,)
                ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            raw_metadata = item.pop('metadata_json', None)
            metadata = json.loads(raw_metadata) if raw_metadata else {}
            item['part_count'] = int(metadata.get('part_count', 1))
            item['marker_repair'] = metadata.get('marker_repair') or {'kind': 'exact', 'changed': False, 'runs': []}
            result.append(item)
        return result

