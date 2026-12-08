from __future__ import annotations

from .constants import FINDING_SEVERITIES
from .constants import QUALITY_STATUSES
from .review_helpers import _normalize_internal_path
from contextlib import closing
import json
import time


class ReportingOperations:
    def replace_book_consistency_findings(self, revision_ids: list[int], findings: list[dict]) -> list[int]:
        # Синхронизирует unresolved BOOK_* findings полного book-wide прогона без накопления устаревших конфликтов.
        normalized_revision_ids = sorted({int(revision_id) for revision_id in revision_ids})
        if not normalized_revision_ids:
            return []
        placeholders = ','.join('?' for _ in normalized_revision_ids)
        finding_ids = []
        with closing(self._connect()) as conn:
            with conn:
                existing_rows = conn.execute(
                    f"SELECT * FROM quality_findings WHERE revision_id IN ({placeholders}) AND check_code GLOB 'BOOK_*' AND resolved_at IS NULL",
                    normalized_revision_ids
                ).fetchall()
                existing_by_signature = {}
                for row in existing_rows:
                    signature = (
                        int(row['revision_id']), row['source_unit_id'], row['check_code'], row['severity'],
                        row['message'], row['evidence_json']
                    )
                    existing_by_signature[signature] = int(row['finding_id'])
                kept_ids = set()
                for finding in findings:
                    revision_id = int(finding['revision_id'])
                    if revision_id not in normalized_revision_ids:
                        raise ValueError(f'Book consistency finding ссылается на revision вне analyzed set: {revision_id}.')
                    severity = finding.get('severity')
                    if severity not in FINDING_SEVERITIES:
                        raise ValueError(f'Неизвестная severity: {severity}')
                    source_unit_id = finding.get('source_unit_id')
                    if source_unit_id is not None:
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
                    evidence = finding.get('evidence')
                    evidence_json = json.dumps(evidence, ensure_ascii=False, sort_keys=True) if evidence is not None else None
                    signature = (revision_id, source_unit_id, finding['code'], severity, finding['message'], evidence_json)
                    finding_id = existing_by_signature.get(signature)
                    if finding_id is None:
                        cursor = conn.execute(
                            """
                            INSERT INTO quality_findings
                            (revision_id, source_unit_id, check_code, severity, message, evidence_json, created_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?)
                            """,
                            (revision_id, source_unit_id, finding['code'], severity, finding['message'], evidence_json, time.time())
                        )
                        finding_id = int(cursor.lastrowid)
                    kept_ids.add(finding_id)
                    finding_ids.append(finding_id)
                stale_ids = [int(row['finding_id']) for row in existing_rows if int(row['finding_id']) not in kept_ids]
                if stale_ids:
                    stale_placeholders = ','.join('?' for _ in stale_ids)
                    conn.execute(
                        f'UPDATE quality_findings SET resolved_at = ? WHERE finding_id IN ({stale_placeholders}) AND resolved_at IS NULL',
                        [time.time(), *stale_ids]
                    )
        return finding_ids


    def build_quality_report_snapshot(self, original_paths: list[str] | None = None) -> dict:
        # Собирает latest-revision snapshot для всего проекта либо точного набора session chapter paths.
        normalized_paths = sorted({_normalize_internal_path(path) for path in (original_paths or []) if path})
        path_clause = ''
        params = []
        if original_paths is not None:
            if normalized_paths:
                placeholders = ','.join('?' for _ in normalized_paths)
                path_clause = f' AND d.original_path IN ({placeholders})'
                params.extend(normalized_paths)
            else:
                path_clause = ' AND 0'
        with closing(self._connect()) as conn:
            revisions = conn.execute(
                f"""
                SELECT r.*, d.original_path, d.source_hash
                FROM translation_revisions r
                JOIN source_documents d ON d.document_id = r.document_id
                WHERE r.revision_id = (
                    SELECT MAX(r2.revision_id)
                    FROM translation_revisions r2
                    JOIN source_documents d2 ON d2.document_id = r2.document_id
                    WHERE d2.original_path = d.original_path
                ){path_clause}
                ORDER BY d.original_path
                """,
                params,
            ).fetchall()
            revision_ids = [int(row['revision_id']) for row in revisions]
            findings_by_revision = {revision_id: [] for revision_id in revision_ids}
            resolved_counts = {revision_id: 0 for revision_id in revision_ids}
            repairs_by_revision = {revision_id: [] for revision_id in revision_ids}
            pending_candidates_by_revision = {revision_id: [] for revision_id in revision_ids}
            repair_count = 0
            pending_candidate_count = 0
            if revision_ids:
                placeholders = ','.join('?' for _ in revision_ids)
                finding_rows = conn.execute(
                    f'SELECT * FROM quality_findings WHERE revision_id IN ({placeholders}) ORDER BY finding_id',
                    revision_ids,
                ).fetchall()
                for row in finding_rows:
                    revision_id = int(row['revision_id'])
                    if row['resolved_at'] is not None:
                        resolved_counts[revision_id] += 1
                        continue
                    item = dict(row)
                    item['evidence'] = json.loads(item['evidence_json']) if item.get('evidence_json') else None
                    item.pop('evidence_json', None)
                    findings_by_revision[revision_id].append(item)
                repair_rows = conn.execute(
                    f'SELECT * FROM revision_repairs WHERE result_revision_id IN ({placeholders}) ORDER BY repair_id',
                    revision_ids,
                ).fetchall()
                repair_count = len(repair_rows)
                for row in repair_rows:
                    item = dict(row)
                    item['source_unit_ids'] = json.loads(item.pop('source_unit_ids_json'))
                    item['target_slot_ids'] = json.loads(item.pop('target_slot_ids_json'))
                    item['verification_result'] = json.loads(item.pop('verification_json')) if item.get('verification_json') else None
                    item.pop('verification_json', None)
                    repairs_by_revision[int(item['result_revision_id'])].append(item)
                candidate_rows = conn.execute(
                    f"SELECT * FROM repair_candidates WHERE draft_revision_id IN ({placeholders}) AND verification_status = 'pending' ORDER BY candidate_id",
                    revision_ids,
                ).fetchall()
                pending_candidate_count = len(candidate_rows)
                for row in candidate_rows:
                    item = dict(row)
                    item['source_unit_ids'] = json.loads(item.pop('source_unit_ids_json'))
                    item['target_slot_ids'] = json.loads(item.pop('target_slot_ids_json'))
                    item['finding_keys'] = json.loads(item.pop('finding_keys_json'))
                    item['verification_result'] = json.loads(item.pop('verification_json')) if item.get('verification_json') else None
                    item.pop('verification_json', None)
                    item.pop('candidate_content', None)
                    item.pop('candidate_provenance_json', None)
                    pending_candidates_by_revision[int(item['draft_revision_id'])].append(item)
        chapters = []
        status_counts = {status: 0 for status in sorted(QUALITY_STATUSES)}
        severity_counts = {severity: 0 for severity in sorted(FINDING_SEVERITIES)}
        needs_review_count = 0
        for row in revisions:
            revision = dict(row)
            revision_id = int(revision['revision_id'])
            status = revision['quality_status']
            status_counts[status] = status_counts.get(status, 0) + 1
            findings = findings_by_revision[revision_id]
            for finding in findings:
                severity_counts[finding['severity']] = severity_counts.get(finding['severity'], 0) + 1
            needs_review = status != 'accepted' or bool(findings)
            if needs_review:
                needs_review_count += 1
            chapters.append({
                'original_path': revision['original_path'],
                'revision_id': revision_id,
                'document_id': revision['document_id'],
                'version_suffix': revision['version_suffix'],
                'provider_id': revision['provider_id'],
                'quality_status': status,
                'source_hash': revision['source_hash'],
                'translation_hash': revision['translation_hash'],
                'created_at': revision['created_at'],
                'needs_review': needs_review,
                'unresolved_findings': findings,
                'resolved_findings_count': resolved_counts[revision_id],
                'repairs': repairs_by_revision[revision_id],
                'pending_repair_candidates': pending_candidates_by_revision[revision_id],
            })
        if not chapters:
            overall_status = 'empty'
        elif status_counts.get('error', 0):
            overall_status = 'error'
        elif status_counts.get('rejected', 0):
            overall_status = 'rejected'
        elif any(status_counts.get(status, 0) for status in ('pending', 'audit_unavailable', 'repair_pending_verify')):
            overall_status = 'pending'
        elif any(status_counts.get(status, 0) for status in ('review_required', 'deterministic_accepted')):
            overall_status = 'review'
        else:
            overall_status = 'accepted'
        return {
            'summary': {
                'overall_status': overall_status,
                'chapter_count': len(chapters),
                'needs_review_count': needs_review_count,
                'repair_count': repair_count,
                'pending_repair_candidate_count': pending_candidate_count,
                'accepted_count': status_counts.get('accepted', 0),
                'deterministic_accepted_count': status_counts.get('deterministic_accepted', 0),
                'audit_unavailable_count': status_counts.get('audit_unavailable', 0),
                'review_required_count': status_counts.get('review_required', 0),
                'repair_pending_verify_count': status_counts.get('repair_pending_verify', 0),
                'rejected_count': status_counts.get('rejected', 0),
                'error_count': status_counts.get('error', 0),
                'status_counts': {key: value for key, value in status_counts.items() if value},
                'unresolved_severity_counts': {key: value for key, value in severity_counts.items() if value},
            },
            'chapters': chapters,
        }


    def build_session_quality_summary(self, original_paths: list[str]) -> dict:
        # Возвращает честный quality итог только для глав текущей session и никогда не подменяет пустой scope всем проектом.
        normalized_paths = sorted({_normalize_internal_path(path) for path in original_paths if path})
        if not normalized_paths:
            return {
                'overall_status': 'empty',
                'chapter_count': 0,
                'requested_chapter_count': 0,
                'found_revision_count': 0,
                'missing_revision_count': 0,
                'missing_revision_paths': [],
                'needs_review_count': 0,
                'repair_count': 0,
                'pending_repair_candidate_count': 0,
                'accepted_count': 0,
                'deterministic_accepted_count': 0,
                'audit_unavailable_count': 0,
                'review_required_count': 0,
                'repair_pending_verify_count': 0,
                'rejected_count': 0,
                'error_count': 0,
                'status_counts': {},
                'unresolved_severity_counts': {},
            }
        snapshot = self.build_quality_report_snapshot(original_paths=normalized_paths)
        found_paths = {chapter['original_path'] for chapter in snapshot['chapters']}
        missing_paths = [path for path in normalized_paths if path not in found_paths]
        summary = dict(snapshot['summary'])
        summary['requested_chapter_count'] = len(normalized_paths)
        summary['found_revision_count'] = len(found_paths)
        summary['missing_revision_count'] = len(missing_paths)
        summary['missing_revision_paths'] = missing_paths
        if missing_paths and summary['overall_status'] not in {'error', 'rejected'}:
            summary['overall_status'] = 'incomplete'
        return summary


    def set_quality_status(self, revision_id: int, status: str) -> None:
        # Изменяет только quality-state, не затрагивая execution/task status.
        if status not in QUALITY_STATUSES:
            raise ValueError(f'Неизвестный quality status: {status}')
        with closing(self._connect()) as conn:
            with conn:
                cursor = conn.execute(
                    'UPDATE translation_revisions SET quality_status = ? WHERE revision_id = ?',
                    (status, revision_id)
                )
                if cursor.rowcount != 1:
                    raise KeyError(f'Translation revision не найдена: {revision_id}')
