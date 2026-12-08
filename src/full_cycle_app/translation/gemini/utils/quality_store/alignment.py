from __future__ import annotations

from .constants import ALIGNMENT_REVIEW_ACTIONS
from contextlib import closing
import json
import sqlite3
import time


class AlignmentOperations:
    def _alignment_review_context_conn(self, conn: sqlite3.Connection, revision_id: int, source_unit_id: str, target_fragment_id: str) -> dict:
        # Проверяет ownership source/target и machine edge одной revision одним SQL snapshot.
        row = conn.execute(
            '''SELECT r.document_id,
                      EXISTS (
                          SELECT 1 FROM source_units u
                          WHERE u.source_unit_id = ? AND u.document_id = r.document_id
                      ) AS source_valid,
                      EXISTS (
                          SELECT 1 FROM translation_alignment_edges e
                          WHERE e.revision_id = r.revision_id AND e.target_fragment_id = ?
                      ) AS target_valid,
                      EXISTS (
                          SELECT 1 FROM translation_alignment_edges e
                          WHERE e.revision_id = r.revision_id AND e.source_unit_id = ? AND e.target_fragment_id = ?
                      ) AS machine_connected
               FROM translation_revisions r
               WHERE r.revision_id = ?''',
            (source_unit_id, target_fragment_id, source_unit_id, target_fragment_id, int(revision_id)),
        ).fetchone()
        if row is None:
            raise KeyError(f'Translation revision не найдена: {revision_id}')
        return dict(row)


    def set_alignment_review_edge(self, revision_id: int, source_unit_id: str, target_fragment_id: str, connected: bool) -> dict:
        # Сохраняет только пользовательское отклонение от immutable machine alignment graph.
        clean_source_unit_id = str(source_unit_id or '').strip()
        clean_target_fragment_id = str(target_fragment_id or '').strip()
        if not clean_source_unit_id or not clean_target_fragment_id:
            raise ValueError('Alignment review требует source_unit_id и target_fragment_id.')
        with closing(self._connect()) as conn:
            with conn:
                context = self._alignment_review_context_conn(
                    conn, int(revision_id), clean_source_unit_id, clean_target_fragment_id,
                )
                if not context['source_valid']:
                    raise ValueError('Source unit не принадлежит source-документу указанной revision.')
                if not context['target_valid']:
                    raise ValueError('Target fragment не принадлежит указанной translation revision.')
                machine_connected = bool(context['machine_connected'])
                desired_connected = bool(connected)
                if desired_connected == machine_connected:
                    conn.execute(
                        '''DELETE FROM alignment_review_overrides
                           WHERE revision_id = ? AND source_unit_id = ? AND target_fragment_id = ?''',
                        (int(revision_id), clean_source_unit_id, clean_target_fragment_id),
                    )
                    return {
                        'revision_id': int(revision_id), 'source_unit_id': clean_source_unit_id,
                        'target_fragment_id': clean_target_fragment_id, 'machine_connected': machine_connected,
                        'connected': desired_connected, 'action': None, 'override_id': None,
                    }
                action = 'add' if desired_connected else 'remove'
                now = time.time()
                conn.execute(
                    '''INSERT INTO alignment_review_overrides
                       (revision_id, source_unit_id, target_fragment_id, action, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?)
                       ON CONFLICT(revision_id, source_unit_id, target_fragment_id) DO UPDATE SET
                           action = excluded.action,
                           updated_at = excluded.updated_at''',
                    (int(revision_id), clean_source_unit_id, clean_target_fragment_id, action, now, now),
                )
                row = conn.execute(
                    '''SELECT * FROM alignment_review_overrides
                       WHERE revision_id = ? AND source_unit_id = ? AND target_fragment_id = ?''',
                    (int(revision_id), clean_source_unit_id, clean_target_fragment_id),
                ).fetchone()
        result = dict(row)
        result['machine_connected'] = machine_connected
        result['connected'] = desired_connected
        return result


    def list_alignment_review_overrides(self, revision_id: int) -> list[dict]:
        # Возвращает review overlay одной immutable translation revision в стабильном порядке.
        with closing(self._connect()) as conn:
            rows = conn.execute(
                '''SELECT * FROM alignment_review_overrides
                   WHERE revision_id = ? ORDER BY override_id''',
                (int(revision_id),),
            ).fetchall()
        return [dict(row) for row in rows]


    @staticmethod
    def _assemble_alignment_review_snapshot(revision_row, source_rows, edge_rows, override_rows) -> dict:
        # Pure in-memory graph assembly shared by single-revision and batched book-wide reads.
        revision_id = int(revision_row['revision_id'])
        source_units = [dict(row) for row in source_rows]
        source_ids = {item['source_unit_id'] for item in source_units}
        machine_edges = []
        target_fragments = {}
        for row in edge_rows:
            edge = dict(row)
            raw_metadata = edge.pop('metadata_json', None)
            edge['metadata'] = json.loads(raw_metadata) if raw_metadata else {}
            machine_edges.append(edge)
            target_fragments.setdefault(edge['target_fragment_id'], {
                'target_fragment_id': edge['target_fragment_id'],
                'target_slot_id': edge['target_slot_id'],
                'translated_text': edge['translated_text'],
                'target_dom_path': edge['target_dom_path'],
                'first_alignment_id': edge['alignment_id'],
            })
        machine_by_key = {
            (edge['source_unit_id'], edge['target_fragment_id']): edge for edge in machine_edges
        }
        effective_by_key = {
            key: {
                'source_unit_id': edge['source_unit_id'], 'target_fragment_id': edge['target_fragment_id'],
                'edge_source': 'machine', 'alignment_kind': edge['alignment_kind'], 'origin': edge['origin'],
            }
            for key, edge in machine_by_key.items()
        }
        overrides = [dict(row) for row in override_rows]
        for override in overrides:
            key = (override['source_unit_id'], override['target_fragment_id'])
            if override['source_unit_id'] not in source_ids or override['target_fragment_id'] not in target_fragments:
                raise RuntimeError(f'Alignment review overlay поврежден для revision {revision_id}: {key}.')
            if override['action'] not in ALIGNMENT_REVIEW_ACTIONS:
                raise RuntimeError(f'Неизвестное alignment review action: {override["action"]}')
            if override['action'] == 'remove':
                effective_by_key.pop(key, None)
            else:
                effective_by_key[key] = {
                    'source_unit_id': override['source_unit_id'], 'target_fragment_id': override['target_fragment_id'],
                    'edge_source': 'review_add', 'alignment_kind': 'USER_LINK', 'origin': 'review_override',
                }
        source_order = {item['source_unit_id']: index for index, item in enumerate(source_units)}
        target_list = sorted(target_fragments.values(), key=lambda item: item['first_alignment_id'])
        target_order = {item['target_fragment_id']: index for index, item in enumerate(target_list)}
        effective_edges = sorted(
            effective_by_key.values(),
            key=lambda item: (
                source_order[item['source_unit_id']], target_order[item['target_fragment_id']], item['target_fragment_id'],
            ),
        )
        return {
            'revision': dict(revision_row),
            'source_units': source_units,
            'target_fragments': target_list,
            'machine_edges': machine_edges,
            'overrides': overrides,
            'effective_edges': effective_edges,
        }


    @staticmethod
    def _id_chunks(values, size: int = 800):
        data = list(values or [])
        chunk_size = max(1, int(size))
        for offset in range(0, len(data), chunk_size):
            yield data[offset:offset + chunk_size]


    def build_alignment_review_snapshots(self, revision_ids: list[int]) -> dict[int, dict]:
        # Book-wide read path: one pooled connection and batched IN queries instead of 4 SQL round-trips per chapter.
        clean_ids = list(dict.fromkeys(int(value) for value in revision_ids or [] if int(value or 0) > 0))
        if not clean_ids:
            return {}
        revision_by_id = {}
        sources_by_document = {}
        edges_by_revision = {}
        overrides_by_revision = {}
        with closing(self._connect()) as conn:
            for chunk in self._id_chunks(clean_ids):
                placeholders = ','.join('?' for _ in chunk)
                rows = conn.execute(
                    f'''SELECT r.revision_id, r.document_id, r.version_suffix, r.translation_hash, r.quality_status,
                               r.created_at, d.original_path, d.source_hash
                        FROM translation_revisions r
                        JOIN source_documents d ON d.document_id = r.document_id
                        WHERE r.revision_id IN ({placeholders})''',
                    tuple(chunk),
                ).fetchall()
                for row in rows:
                    revision_by_id[int(row['revision_id'])] = row
            document_ids = list(dict.fromkeys(str(row['document_id']) for row in revision_by_id.values()))
            for chunk in self._id_chunks(document_ids):
                placeholders = ','.join('?' for _ in chunk)
                rows = conn.execute(
                    f'''SELECT source_unit_id, document_id, unit_index, raw_unit_id, translation_order, dom_path,
                               source_text, source_text_hash, unit_kind
                        FROM source_units
                        WHERE document_id IN ({placeholders}) AND translation_order IS NOT NULL
                        ORDER BY document_id, translation_order, unit_index''',
                    tuple(chunk),
                ).fetchall()
                for row in rows:
                    sources_by_document.setdefault(str(row['document_id']), []).append(row)
            for chunk in self._id_chunks(clean_ids):
                placeholders = ','.join('?' for _ in chunk)
                rows = conn.execute(
                    f'''SELECT alignment_id, revision_id, source_unit_id, target_fragment_id, target_slot_id, translated_text,
                               alignment_kind, origin, target_dom_path, part_index, metadata_json
                        FROM translation_alignment_edges
                        WHERE revision_id IN ({placeholders}) ORDER BY revision_id, alignment_id''',
                    tuple(chunk),
                ).fetchall()
                for row in rows:
                    edges_by_revision.setdefault(int(row['revision_id']), []).append(row)
                rows = conn.execute(
                    f'''SELECT override_id, revision_id, source_unit_id, target_fragment_id, action, created_at, updated_at
                        FROM alignment_review_overrides
                        WHERE revision_id IN ({placeholders}) ORDER BY revision_id, override_id''',
                    tuple(chunk),
                ).fetchall()
                for row in rows:
                    overrides_by_revision.setdefault(int(row['revision_id']), []).append(row)

        snapshots = {}
        for revision_id in clean_ids:
            revision_row = revision_by_id.get(revision_id)
            if revision_row is None:
                continue
            try:
                snapshots[revision_id] = self._assemble_alignment_review_snapshot(
                    revision_row,
                    sources_by_document.get(str(revision_row['document_id']), []),
                    edges_by_revision.get(revision_id, []),
                    overrides_by_revision.get(revision_id, []),
                )
            except (KeyError, RuntimeError, ValueError, TypeError, json.JSONDecodeError):
                # A damaged revision must not make the entire book-wide consistency scan unavailable.
                continue
        return snapshots


    def build_alignment_review_snapshot(self, revision_id: int) -> dict:
        # Single chapter compatibility wrapper over the same batched snapshot implementation.
        clean_id = int(revision_id)
        snapshot = self.build_alignment_review_snapshots([clean_id]).get(clean_id)
        if snapshot is None:
            raise KeyError(f'Translation revision не найдена или повреждена: {clean_id}')
        return snapshot

