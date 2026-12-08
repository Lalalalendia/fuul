from __future__ import annotations

from .constants import FINDING_SEVERITIES
from .constants import REPAIR_CANDIDATE_STATUSES
from .review_helpers import _normalize_internal_path
from .review_helpers import _sha256_text
from contextlib import closing
import json
import time


class FindingsOperations:
    def get_source_unit(self, source_unit_id: str) -> dict | None:
        # Возвращает одну canonical source unit по постоянному document-scoped ID.
        with closing(self._connect()) as conn:
            row = conn.execute(
                'SELECT * FROM source_units WHERE source_unit_id = ?',
                (source_unit_id,)
            ).fetchone()
        return dict(row) if row else None


    def get_revision(self, revision_id: int) -> dict | None:
        # Возвращает revision вместе с immutable source identity.
        with closing(self._connect()) as conn:
            row = conn.execute(
                """
                SELECT r.*, d.original_path, d.source_hash, d.source_content
                FROM translation_revisions r
                JOIN source_documents d ON d.document_id = r.document_id
                WHERE r.revision_id = ?
                """,
                (revision_id,)
            ).fetchone()
        return dict(row) if row else None


    def list_revisions(self, original_path: str) -> list[dict]:
        # Возвращает все revisions всех source-версий указанной главы.
        normalized_path = _normalize_internal_path(original_path)
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT r.*, d.original_path, d.source_hash
                FROM translation_revisions r
                JOIN source_documents d ON d.document_id = r.document_id
                WHERE d.original_path = ?
                ORDER BY r.revision_id
                """,
                (normalized_path,)
            ).fetchall()
        return [dict(row) for row in rows]


    def add_finding(self, revision_id: int, check_code: str, severity: str, message: str, evidence=None, source_unit_id: str | None = None) -> int:
        # Сохраняет QA finding только для canonical source unit той же translation revision.
        if severity not in FINDING_SEVERITIES:
            raise ValueError(f'Неизвестная severity: {severity}')
        if source_unit_id is not None:
            with closing(self._connect()) as conn:
                belongs = conn.execute(
                    """
                    SELECT 1
                    FROM source_units u
                    JOIN translation_revisions r ON r.document_id = u.document_id
                    WHERE r.revision_id = ? AND u.source_unit_id = ?
                    """,
                    (revision_id, source_unit_id)
                ).fetchone()
            if belongs is None:
                raise ValueError(f'Source unit {source_unit_id} не принадлежит revision {revision_id}.')
        evidence_json = json.dumps(evidence, ensure_ascii=False, sort_keys=True) if evidence is not None else None
        with closing(self._connect()) as conn:
            with conn:
                cursor = conn.execute(
                    """
                    INSERT INTO quality_findings
                    (revision_id, source_unit_id, check_code, severity, message, evidence_json, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (revision_id, source_unit_id, check_code, severity, message, evidence_json, time.time())
                )
                finding_id = cursor.lastrowid
        return int(finding_id)


    def add_findings(self, revision_id: int, findings: list[dict]) -> list[int]:
        # Атомарно сохраняет QA findings через один ownership snapshot, один dedup snapshot и batch insert.
        if not findings:
            return []
        with closing(self._connect()) as conn:
            with conn:
                revision_row = conn.execute(
                    'SELECT document_id FROM translation_revisions WHERE revision_id = ?',
                    (revision_id,)
                ).fetchone()
                if revision_row is None:
                    raise KeyError(f'Translation revision не найдена: {revision_id}')
                prepared = []
                requested_source_unit_ids = set()
                for finding in findings:
                    severity = finding.get('severity')
                    if severity not in FINDING_SEVERITIES:
                        raise ValueError(f'Неизвестная severity: {severity}')
                    source_unit_id = finding.get('source_unit_id')
                    if source_unit_id is not None:
                        requested_source_unit_ids.add(source_unit_id)
                    evidence = finding.get('evidence')
                    evidence_json = json.dumps(evidence, ensure_ascii=False, sort_keys=True) if evidence is not None else None
                    signature = (source_unit_id, finding['code'], severity, finding['message'], evidence_json)
                    prepared.append((signature, source_unit_id, finding['code'], severity, finding['message'], evidence_json))
                if requested_source_unit_ids:
                    owned_source_unit_ids = {
                        row['source_unit_id']
                        for row in conn.execute(
                            'SELECT source_unit_id FROM source_units WHERE document_id = ?',
                            (revision_row['document_id'],)
                        ).fetchall()
                    }
                    for _, source_unit_id, _, _, _, _ in prepared:
                        if source_unit_id is not None and source_unit_id not in owned_source_unit_ids:
                            raise ValueError(f'Source unit {source_unit_id} не принадлежит revision {revision_id}.')
                existing_rows = conn.execute(
                    """
                    SELECT finding_id, source_unit_id, check_code, severity, message, evidence_json
                    FROM quality_findings
                    WHERE revision_id = ? AND resolved_at IS NULL
                    ORDER BY finding_id
                    """,
                    (revision_id,)
                ).fetchall()
                finding_id_by_signature = {}
                for row in existing_rows:
                    signature = (row['source_unit_id'], row['check_code'], row['severity'], row['message'], row['evidence_json'])
                    finding_id_by_signature.setdefault(signature, int(row['finding_id']))
                new_rows_by_signature = {}
                for signature, source_unit_id, code, severity, message, evidence_json in prepared:
                    if signature not in finding_id_by_signature and signature not in new_rows_by_signature:
                        new_rows_by_signature[signature] = (revision_id, source_unit_id, code, severity, message, evidence_json, time.time())
                if new_rows_by_signature:
                    conn.executemany(
                        """
                        INSERT INTO quality_findings
                        (revision_id, source_unit_id, check_code, severity, message, evidence_json, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        list(new_rows_by_signature.values())
                    )
                    last_finding_id = int(conn.execute('SELECT last_insert_rowid()').fetchone()[0])
                    first_finding_id = last_finding_id - len(new_rows_by_signature) + 1
                    for finding_id, signature in enumerate(new_rows_by_signature, start=first_finding_id):
                        finding_id_by_signature[signature] = finding_id
        return [finding_id_by_signature[item[0]] for item in prepared]


    def get_findings(self, revision_id: int) -> list[dict]:
        # Возвращает findings одной revision в стабильном порядке создания.
        with closing(self._connect()) as conn:
            rows = conn.execute(
                'SELECT * FROM quality_findings WHERE revision_id = ? ORDER BY finding_id',
                (revision_id,)
            ).fetchall()
        return [dict(row) for row in rows]


    def get_unresolved_findings(self, revision_id: int) -> list[dict]:
        # Возвращает только незакрытые findings exact revision для финального quality-state решения.
        with closing(self._connect()) as conn:
            rows = conn.execute(
                'SELECT * FROM quality_findings WHERE revision_id = ? AND resolved_at IS NULL ORDER BY finding_id',
                (revision_id,)
            ).fetchall()
        return [dict(row) for row in rows]


    def resolve_findings(self, finding_ids: list[int]) -> int:
        # Помечает только указанные unresolved findings исправленными одной транзакцией.
        if not finding_ids:
            return 0
        normalized_ids = [int(finding_id) for finding_id in finding_ids]
        placeholders = ','.join('?' for _ in normalized_ids)
        with closing(self._connect()) as conn:
            with conn:
                cursor = conn.execute(
                    f'UPDATE quality_findings SET resolved_at = ? WHERE finding_id IN ({placeholders}) AND resolved_at IS NULL',
                    [time.time(), *normalized_ids]
                )
                return int(cursor.rowcount)


    def record_repair_link(self, source_revision_id: int, result_revision_id: int, source_unit_ids=None, target_slot_ids=None, verification_result=None) -> int:
        # Идемпотентно связывает draft с verified repair revision и сохраняет exact scoped verifier evidence.
        if source_revision_id == result_revision_id:
            raise ValueError('Targeted repair должен создавать отдельную result revision.')
        source_unit_ids_json = json.dumps(sorted(set(source_unit_ids or [])), ensure_ascii=False)
        target_slot_ids_json = json.dumps(sorted(set(target_slot_ids or [])), ensure_ascii=False)
        verification_json = json.dumps(verification_result, ensure_ascii=False, sort_keys=True) if verification_result is not None else None
        with closing(self._connect()) as conn:
            with conn:
                revision_pair = conn.execute(
                    """
                    SELECT source.document_id AS source_document_id, result.document_id AS result_document_id
                    FROM translation_revisions source, translation_revisions result
                    WHERE source.revision_id = ? AND result.revision_id = ?
                    """,
                    (source_revision_id, result_revision_id)
                ).fetchone()
                if revision_pair is None:
                    raise KeyError('Одна из translation revisions для targeted repair не найдена.')
                if revision_pair['source_document_id'] != revision_pair['result_document_id']:
                    raise ValueError('Targeted repair revisions должны принадлежать одному source document.')
                conn.execute(
                    """
                    INSERT INTO revision_repairs
                    (source_revision_id, result_revision_id, source_unit_ids_json, target_slot_ids_json,
                     verification_status, verification_json, created_at)
                    VALUES (?, ?, ?, ?, 'verified', ?, ?)
                    ON CONFLICT(source_revision_id, result_revision_id) DO UPDATE SET
                        source_unit_ids_json = excluded.source_unit_ids_json,
                        target_slot_ids_json = excluded.target_slot_ids_json,
                        verification_status = 'verified',
                        verification_json = excluded.verification_json
                    """,
                    (source_revision_id, result_revision_id, source_unit_ids_json, target_slot_ids_json, verification_json, time.time())
                )
                row = conn.execute(
                    """
                    SELECT repair_id
                    FROM revision_repairs
                    WHERE source_revision_id = ? AND result_revision_id = ?
                    """,
                    (source_revision_id, result_revision_id)
                ).fetchone()
        if row is None:
            raise RuntimeError('Не удалось сохранить targeted repair link.')
        return int(row['repair_id'])


    def list_repair_links(self, revision_id: int) -> list[dict]:
        # Возвращает repair lineage вместе с persisted scoped-verification verdicts.
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT *
                FROM revision_repairs
                WHERE source_revision_id = ? OR result_revision_id = ?
                ORDER BY repair_id
                """,
                (revision_id, revision_id)
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item['source_unit_ids'] = json.loads(item.pop('source_unit_ids_json'))
            item['target_slot_ids'] = json.loads(item.pop('target_slot_ids_json'))
            item['verification_result'] = json.loads(item.pop('verification_json')) if item.get('verification_json') else None
            item.pop('verification_json', None)
            result.append(item)
        return result


    def record_pending_repair_candidate(self, draft_revision_id: int, candidate_content: str, candidate_provenance=None, source_unit_ids=None, target_slot_ids=None, finding_keys=None, verification_result=None, error: str | None = None) -> int:
        # Идемпотентно сохраняет непубликованный repair candidate для будущего scoped verify retry или review.
        if not isinstance(candidate_content, str) or not candidate_content.strip():
            raise ValueError('Repair candidate не может быть пустым.')
        candidate_hash = _sha256_text(candidate_content)
        candidate_provenance_json = json.dumps(candidate_provenance or [], ensure_ascii=False, sort_keys=True)
        source_unit_ids_json = json.dumps(sorted(set(source_unit_ids or [])), ensure_ascii=False)
        target_slot_ids_json = json.dumps(sorted(set(target_slot_ids or [])), ensure_ascii=False)
        finding_keys_json = json.dumps(sorted(set(finding_keys or [])), ensure_ascii=False)
        verification_json = json.dumps(verification_result, ensure_ascii=False, sort_keys=True) if verification_result is not None else None
        now = time.time()
        with closing(self._connect()) as conn:
            with conn:
                draft = conn.execute(
                    'SELECT document_id, translated_content FROM translation_revisions WHERE revision_id = ?',
                    (draft_revision_id,)
                ).fetchone()
                if draft is None:
                    raise KeyError(f'Draft translation revision не найдена: {draft_revision_id}')
                if _sha256_text(draft['translated_content']) == candidate_hash:
                    raise ValueError('Repair candidate должен отличаться от опубликованного draft.')
                source_ids = json.loads(source_unit_ids_json)
                if source_ids:
                    placeholders = ','.join('?' for _ in source_ids)
                    rows = conn.execute(
                        f'SELECT source_unit_id FROM source_units WHERE document_id = ? AND source_unit_id IN ({placeholders})',
                        [draft['document_id'], *source_ids]
                    ).fetchall()
                    if {row['source_unit_id'] for row in rows} != set(source_ids):
                        raise ValueError('Repair candidate ссылается на source units другого document.')
                conn.execute(
                    """
                    INSERT INTO repair_candidates
                    (draft_revision_id, candidate_hash, candidate_content, candidate_provenance_json,
                     source_unit_ids_json, target_slot_ids_json, finding_keys_json, verification_status,
                     verification_json, error, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?, ?)
                    ON CONFLICT(draft_revision_id, candidate_hash) DO UPDATE SET
                        candidate_provenance_json = excluded.candidate_provenance_json,
                        source_unit_ids_json = excluded.source_unit_ids_json,
                        target_slot_ids_json = excluded.target_slot_ids_json,
                        finding_keys_json = excluded.finding_keys_json,
                        verification_status = 'pending',
                        verification_json = excluded.verification_json,
                        error = excluded.error,
                        updated_at = excluded.updated_at
                    """,
                    (
                        draft_revision_id, candidate_hash, candidate_content, candidate_provenance_json,
                        source_unit_ids_json, target_slot_ids_json, finding_keys_json,
                        verification_json, error, now, now,
                    )
                )
                row = conn.execute(
                    'SELECT candidate_id FROM repair_candidates WHERE draft_revision_id = ? AND candidate_hash = ?',
                    (draft_revision_id, candidate_hash)
                ).fetchone()
        if row is None:
            raise RuntimeError('Не удалось сохранить pending repair candidate.')
        return int(row['candidate_id'])


    def update_repair_candidate_status(self, candidate_id: int, status: str, verification_result=None, error: str | None = None) -> None:
        # Обновляет только verify-state durable repair candidate без изменения опубликованной revision.
        if status not in REPAIR_CANDIDATE_STATUSES:
            raise ValueError(f'Неизвестный repair candidate status: {status}')
        verification_json = json.dumps(verification_result, ensure_ascii=False, sort_keys=True) if verification_result is not None else None
        with closing(self._connect()) as conn:
            with conn:
                cursor = conn.execute(
                    'UPDATE repair_candidates SET verification_status = ?, verification_json = ?, error = ?, updated_at = ? WHERE candidate_id = ?',
                    (status, verification_json, error, time.time(), candidate_id)
                )
                if cursor.rowcount != 1:
                    raise KeyError(f'Repair candidate не найден: {candidate_id}')


    def get_repair_candidate(self, candidate_id: int) -> dict | None:
        # Возвращает один decoded durable candidate для отдельной quality-verify task.
        with closing(self._connect()) as conn:
            row = conn.execute('SELECT * FROM repair_candidates WHERE candidate_id = ?', (int(candidate_id),)).fetchone()
        if row is None:
            return None
        item = dict(row)
        item['candidate_provenance'] = json.loads(item.pop('candidate_provenance_json'))
        item['source_unit_ids'] = json.loads(item.pop('source_unit_ids_json'))
        item['target_slot_ids'] = json.loads(item.pop('target_slot_ids_json'))
        item['finding_keys'] = json.loads(item.pop('finding_keys_json'))
        item['verification_result'] = json.loads(item.pop('verification_json')) if item.get('verification_json') else None
        item.pop('verification_json', None)
        return item


    def list_repair_candidates(self, draft_revision_id: int | None = None, status: str | None = None) -> list[dict]:
        # Возвращает decoded durable repair candidates с опциональной фильтрацией по draft и verify-state.
        if status is not None and status not in REPAIR_CANDIDATE_STATUSES:
            raise ValueError(f'Неизвестный repair candidate status: {status}')
        clauses = []
        params = []
        if draft_revision_id is not None:
            clauses.append('draft_revision_id = ?')
            params.append(int(draft_revision_id))
        if status is not None:
            clauses.append('verification_status = ?')
            params.append(status)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ''
        with closing(self._connect()) as conn:
            rows = conn.execute(
                f'SELECT * FROM repair_candidates{where} ORDER BY candidate_id',
                params
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item['candidate_provenance'] = json.loads(item.pop('candidate_provenance_json'))
            item['source_unit_ids'] = json.loads(item.pop('source_unit_ids_json'))
            item['target_slot_ids'] = json.loads(item.pop('target_slot_ids_json'))
            item['finding_keys'] = json.loads(item.pop('finding_keys_json'))
            item['verification_result'] = json.loads(item.pop('verification_json')) if item.get('verification_json') else None
            item.pop('verification_json', None)
            result.append(item)
        return result


    def refresh_quality_status(self, revision_id: int, *, completed: bool = True) -> str:
        # Пересчитывает explicit quality-state exact revision из unresolved durable findings.
        if not completed:
            status = 'audit_unavailable'
        else:
            severities = {finding['severity'] for finding in self.get_unresolved_findings(revision_id)}
            if severities.intersection({'high', 'critical'}):
                status = 'rejected'
            elif severities.intersection({'warning', 'medium'}):
                status = 'review_required'
            else:
                status = 'accepted'
        self.set_quality_status(revision_id, status)
        return status

