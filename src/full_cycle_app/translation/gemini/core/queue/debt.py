from __future__ import annotations

from .helpers import _payload_with_recovery_checkpoint
from .helpers import _translation_debt_source_chars
import json
import time
import uuid


class DebtOperations:
    def defer_task_for_translation_debt(self, worker_id: str, task_info: tuple, checkpoint: dict, debts: list[dict]) -> list[str]:
        # Атомарно переводит current task в held и сохраняет debt. Возврат parent после debt — только локальная финализация.
        from ..request_packing import debt_scope_hash
        if not debts:
            return []
        task_id, payload = task_info
        original_payload = payload
        checkpoint = dict(checkpoint or {})
        # Этот marker принципиален для deferred recovery: когда targeted debt закрыт,
        # parent разрешено только локально собрать/провалидировать из checkpoint+results.
        # Повтор полного translation/chunk API из такого parent запрещен.
        checkpoint['deferred_recovery'] = True
        checkpoint['finalize_only'] = True
        now = time.time()
        debt_ids = []
        with self._get_write_conn(debt_changed=True) as conn:
            updated = self._transition_task_in_conn(
                conn, task_id, expected_statuses=('in_progress',), expected_worker_id=worker_id,
                new_status='held', clear_worker=True, new_payload=_payload_with_recovery_checkpoint(payload, checkpoint),
            )
            if not updated:
                return []
            rows = []
            for debt in debts:
                debt_id = str(debt.get('debt_id') or uuid.uuid4())
                debt_ids.append(debt_id)
                payload = dict(debt.get('payload') or {})
                job_id = str(debt.get('job_id') or debt_id)
                chapter_path = str(debt.get('chapter_path') or '')
                payload['scope_version'] = 1
                payload['scope_hash'] = debt_scope_hash(str(task_id), job_id, chapter_path, payload)
                rows.append((
                    debt_id, str(task_id), str(debt['debt_kind']), job_id,
                    chapter_path, json.dumps(payload, ensure_ascii=False, separators=(',', ':')),
                    _translation_debt_source_chars(payload), 'pending', now, now,
                ))
            conn.executemany(
                "INSERT INTO translation_debts (debt_id, parent_task_id, debt_kind, job_id, chapter_path, payload_json, source_chars, status, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
        self._log(f"[DEBT] Task {task_id} отложен: durable debt jobs={len(debt_ids)}.")
        self.note_primary_translation_progress(original_payload)
        self._safe_request_ui_update()
        return debt_ids


    def clear_terminal_translation_debt_for_fresh_retry(self, parent_task_id: str | uuid.UUID) -> dict:
        # Удаляет только terminal debt старой попытки перед единственным fresh retry, чтобы прошлые failed results не отравили новый coverage.
        parent_id = str(parent_task_id)
        with self._get_write_conn(debt_changed=True) as conn:
            active = conn.execute(
                "SELECT COUNT(*) FROM translation_debts WHERE parent_task_id = ? AND status IN ('pending','in_progress')",
                (parent_id,),
            ).fetchone()[0]
            if int(active or 0) > 0:
                return {'allowed': False, 'deleted': 0, 'active': int(active or 0)}
            row = conn.execute(
                "SELECT COUNT(*) FROM translation_debts WHERE parent_task_id = ?",
                (parent_id,),
            ).fetchone()
            deleted = int(row[0] or 0) if row else 0
            if deleted:
                conn.execute("DELETE FROM translation_debts WHERE parent_task_id = ?", (parent_id,))
        return {'allowed': True, 'deleted': deleted, 'active': 0}


    def has_pending_translation_debt(self) -> bool:
        # Возвращает cached pending-debt flag и обращается к SQLite только после debt transition.
        with self._debt_cache_lock:
            revision = self._debt_state_revision
            if self._pending_debt_cache_revision == revision:
                return bool(self._pending_debt_cache)
        with self._get_read_only_conn() as conn:
            pending = conn.execute("SELECT 1 FROM translation_debts WHERE status = 'pending' LIMIT 1").fetchone() is not None
        with self._debt_cache_lock:
            if self._debt_state_revision == revision:
                self._pending_debt_cache = bool(pending)
                self._pending_debt_cache_revision = revision
        return bool(pending)


    def translation_debt_summary(self) -> dict:
        # Возвращает cached debt summary из SQL-агрегаций без декодирования payload_json.
        with self._debt_cache_lock:
            revision = self._debt_state_revision
            if self._debt_summary_cache_revision == revision and self._debt_summary_cache is not None:
                cached = self._debt_summary_cache
                return {key: dict(value) if isinstance(value, dict) else value for key, value in cached.items()}
        with self._get_read_only_conn() as conn:
            kind_rows = conn.execute(
                """
                SELECT debt_kind, status, COUNT(*) AS debt_count, COALESCE(SUM(source_chars), 0) AS source_chars,
                       MIN(created_at) AS oldest_created_at
                FROM translation_debts
                WHERE status IN ('pending','in_progress')
                GROUP BY debt_kind, status
                """
            ).fetchall()
            parent_row = conn.execute(
                """
                SELECT COUNT(*) AS parent_count,
                       COALESCE(SUM(CASE WHEN active_count = 1 AND pending_count = 1 THEN 1 ELSE 0 END), 0) AS closable_parent_count
                FROM (
                    SELECT parent_task_id, COUNT(*) AS active_count,
                           SUM(CASE WHEN status = 'pending' THEN 1 ELSE 0 END) AS pending_count
                    FROM translation_debts
                    WHERE status IN ('pending','in_progress')
                    GROUP BY parent_task_id
                )
                """
            ).fetchone()
        counts = {}
        pending_by_kind = {}
        source_chars_by_kind = {}
        pending_source_chars_by_kind = {}
        pending_count = 0
        active_count = 0
        source_chars = 0
        oldest_pending_created_at = None
        for row in kind_rows:
            kind = str(row['debt_kind'])
            count = int(row['debt_count'] or 0)
            chars = int(row['source_chars'] or 0)
            counts[kind] = counts.get(kind, 0) + count
            source_chars_by_kind[kind] = source_chars_by_kind.get(kind, 0) + chars
            active_count += count
            if row['status'] == 'pending':
                pending_count += count
                source_chars += chars
                pending_by_kind[kind] = count
                pending_source_chars_by_kind[kind] = chars
                created_at = row['oldest_created_at']
                if created_at is not None:
                    created_at = float(created_at)
                    if oldest_pending_created_at is None or created_at < oldest_pending_created_at:
                        oldest_pending_created_at = created_at
        summary = {
            'pending_count': pending_count, 'active_count': active_count, 'source_chars': source_chars,
            'pending_by_kind': pending_by_kind, 'pending_source_chars_by_kind': pending_source_chars_by_kind,
            'source_chars_by_kind': source_chars_by_kind, 'by_kind': counts,
            'parent_count': int(parent_row['parent_count'] or 0) if parent_row else 0,
            'closable_parent_count': int(parent_row['closable_parent_count'] or 0) if parent_row else 0,
            'oldest_pending_created_at': oldest_pending_created_at,
        }
        with self._debt_cache_lock:
            if self._debt_state_revision == revision:
                self._debt_summary_cache = {key: dict(value) if isinstance(value, dict) else value for key, value in summary.items()}
                self._debt_summary_cache_revision = revision
                self._pending_debt_cache = pending_count > 0
                self._pending_debt_cache_revision = revision
        return summary


    def claim_translation_debt_pack(self, worker_id: str, max_jobs: int = 24, max_source_chars: int = 12000) -> list[dict]:
        # Атомарно claim-ит same-kind debt pack по materialized char-cost без correlated/N+1 COUNT.
        max_jobs = max(1, int(max_jobs or 1))
        max_source_chars = max(1, int(max_source_chars or 1))
        claimed = []
        with self._get_write_conn(debt_changed=True) as conn:
            rows = conn.execute(
                """
                WITH active_parent_counts AS (
                    SELECT parent_task_id, COUNT(*) AS unresolved_count
                    FROM translation_debts
                    WHERE status IN ('pending','in_progress')
                    GROUP BY parent_task_id
                )
                SELECT debt.*, parent.unresolved_count
                FROM translation_debts AS debt
                JOIN active_parent_counts AS parent ON parent.parent_task_id = debt.parent_task_id
                WHERE debt.status = 'pending'
                ORDER BY parent.unresolved_count ASC, debt.created_at, debt.debt_id
                """
            ).fetchall()
            if not rows:
                return []
            selected_kind = rows[0]['debt_kind']
            # Alignment shape остается session-wide feedback-first: второй worker ждет terminal результата первого.
            if selected_kind == 'alignment':
                alignment_inflight = conn.execute(
                    "SELECT 1 FROM translation_debts WHERE debt_kind = 'alignment' AND status = 'in_progress' LIMIT 1"
                ).fetchone()
                if alignment_inflight:
                    return []
            total_chars = 0
            selected_rows = []
            for row in rows:
                if row['debt_kind'] != selected_kind or len(selected_rows) >= max_jobs:
                    continue
                item_chars = max(0, int(row['source_chars'] or 0))
                if selected_rows and total_chars + item_chars > max_source_chars:
                    continue
                selected_rows.append(row)
                total_chars += item_chars
            for row in selected_rows:
                try:
                    payload = json.loads(row['payload_json']) if row['payload_json'] else {}
                except (json.JSONDecodeError, TypeError):
                    payload = {}
                data = dict(row)
                data['payload'] = payload
                data['closes_parent'] = int(row['unresolved_count'] or 0) == 1
                claimed.append(data)
            if claimed:
                ids = [item['debt_id'] for item in claimed]
                placeholders = ','.join('?' for _ in ids)
                conn.execute(f"UPDATE translation_debts SET status = 'in_progress', worker_id = ?, updated_at = ? WHERE debt_id IN ({placeholders}) AND status = 'pending'", (worker_id, time.time(), *ids))
        return claimed


    def release_translation_debt_pack(self, worker_id: str, debt_ids: list[str], error: str = '') -> int:
        # Ограничивает provider-level failures: pending -> shrink retry -> terminal failed, без бесконечного RPD loop.
        if not debt_ids:
            return 0
        placeholders = ','.join('?' for _ in debt_ids)
        parent_ids = set()
        updated_count = 0
        now = time.time()
        with self._get_write_conn(debt_changed=True) as conn:
            rows = conn.execute(
                f"SELECT debt_id, parent_task_id, attempts FROM translation_debts WHERE debt_id IN ({placeholders}) AND status = 'in_progress' AND worker_id = ?",
                (*debt_ids, worker_id),
            ).fetchall()
            normalized_error = str(error or '').upper()
            non_countable = any(marker in normalized_error for marker in (
                'GRACEFUL SHUTDOWN', 'CANCELLED', 'CANCELED', 'RPD BUDGET EXHAUSTED', 'BEFORE PROVIDER START',
                'NOT ATTEMPTED', 'NON_COUNTABLE', 'TEMPORARY LIMIT', 'NETWORK ERROR', 'HIGH DEMAND',
                'HTTP 503', ' 503', 'HTTP 429', ' 429'
            ))
            for row in rows:
                attempts = int(row['attempts'] or 0) + (0 if non_countable else 1)
                status = 'failed' if not non_countable and attempts >= 3 else 'pending'
                cursor = conn.execute(
                    "UPDATE translation_debts SET status = ?, worker_id = NULL, attempts = ?, updated_at = ?, error = ? WHERE debt_id = ? AND status = 'in_progress' AND worker_id = ?",
                    (status, attempts, now, str(error or ''), row['debt_id'], worker_id),
                )
                updated_count += cursor.rowcount
                if cursor.rowcount:
                    parent_ids.add(row['parent_task_id'])
            for parent_id in parent_ids:
                active = conn.execute(
                    "SELECT 1 FROM translation_debts WHERE parent_task_id = ? AND status IN ('pending','in_progress') LIMIT 1",
                    (parent_id,),
                ).fetchone()
                if not active:
                    conn.execute(
                        "UPDATE tasks SET status = 'pending', worker_id = NULL, priority = 1 WHERE task_id = ? AND status = 'held'",
                        (parent_id,),
                    )
        if updated_count:
            self._safe_request_ui_update()
        return updated_count


    def complete_translation_debt_pack(self, worker_id: str, accepted: dict[str, dict], errors: dict[str, str]) -> dict:
        # Коммитит targeted debt. Закрытый parent возвращается только как finalize-only checkpoint, не как новый перевод.
        from ..request_packing import (
            debt_scope_hash, expand_alignment_payload_for_context_echo, expand_missing_payload_for_context_echo,
            repair_error_candidate_fingerprint, repair_error_code, repair_error_reason,
        )
        parent_ids = set()
        now = time.time()
        with self._get_write_conn(debt_changed=True) as conn:
            for debt_id, result in accepted.items():
                row = conn.execute(
                    "SELECT parent_task_id, job_id, chapter_path, payload_json FROM translation_debts WHERE debt_id = ? AND status = 'in_progress' AND worker_id = ?",
                    (debt_id, worker_id),
                ).fetchone()
                if not row:
                    continue
                parent_ids.add(row['parent_task_id'])
                payload = json.loads(row['payload_json']) if row['payload_json'] else {}
                expected_scope_hash = debt_scope_hash(row['parent_task_id'], row['job_id'], row['chapter_path'], payload)
                stored_scope_hash = str(payload.get('scope_hash') or '')
                result_scope_hash = str(result.get('scope_hash') or '')
                if (stored_scope_hash and stored_scope_hash != expected_scope_hash) or result_scope_hash != expected_scope_hash:
                    conn.execute(
                        "UPDATE translation_debts SET status = 'failed', worker_id = NULL, updated_at = ?, error = ? WHERE debt_id = ?",
                        (now, 'INTERNAL_SCOPE_MISMATCH: debt result provenance не совпадает с durable source scope', debt_id),
                    )
                    continue
                conn.execute("UPDATE translation_debts SET result_json = ?, status = 'completed', worker_id = NULL, updated_at = ?, error = NULL WHERE debt_id = ?", (json.dumps(result, ensure_ascii=False, separators=(',', ':')), now, debt_id))
            stubborn_failed_ids = []
            terminal_failed_ids = []
            expanded_alignment_ids = []
            expanded_alignment_failed_ids = []
            expanded_missing_ids = []
            expanded_missing_failed_ids = []
            for debt_id, error in errors.items():
                row = conn.execute(
                    "SELECT parent_task_id, job_id, chapter_path, payload_json, source_chars, attempts, debt_kind, error FROM translation_debts WHERE debt_id = ? AND status = 'in_progress' AND worker_id = ?",
                    (debt_id, worker_id),
                ).fetchone()
                if not row:
                    continue
                parent_ids.add(row['parent_task_id'])
                attempts_before = int(row['attempts'] or 0)
                attempts = attempts_before + 1
                error_text = str(error or '')
                previous_error = str(row['error'] or '')
                debt_kind = str(row['debt_kind'] or '')
                try:
                    durable_payload = json.loads(row['payload_json']) if row['payload_json'] else {}
                except (json.JSONDecodeError, TypeError):
                    durable_payload = {}
                alignment_expanded_already = bool(durable_payload.get('alignment_window_expanded'))
                missing_expanded_already = bool(durable_payload.get('missing_window_expanded'))
                expanded_already = alignment_expanded_already or missing_expanded_already or bool(durable_payload.get('editable_window_expanded'))
                error_code = repair_error_code(error_text)

                # Первый CONTEXT_ECHO не повторяет тот же узкий repair. Для alignment и missing один раз расширяем
                # editable scope на заранее materialized соседние target segments и пересчитываем provenance/source cost.
                if debt_kind in {'alignment', 'missing'} and error_code == 'CONTEXT_ECHO' and not expanded_already and attempts < 3:
                    expander = expand_alignment_payload_for_context_echo if debt_kind == 'alignment' else expand_missing_payload_for_context_echo
                    expanded_payload = expander(durable_payload)
                    if expanded_payload is not None:
                        expanded_payload['scope_version'] = 2
                        expanded_payload['scope_hash'] = debt_scope_hash(
                            row['parent_task_id'], row['job_id'], row['chapter_path'], expanded_payload
                        )
                        source_chars = _translation_debt_source_chars(expanded_payload)
                        conn.execute(
                            "UPDATE translation_debts SET status = 'pending', worker_id = NULL, attempts = ?, updated_at = ?, error = ?, payload_json = ?, source_chars = ? WHERE debt_id = ?",
                            (
                                attempts, now, error_text,
                                json.dumps(expanded_payload, ensure_ascii=False, separators=(',', ':')),
                                source_chars, debt_id,
                            ),
                        )
                        if debt_kind == 'alignment':
                            expanded_alignment_ids.append(str(debt_id))
                        else:
                            expanded_missing_ids.append(str(debt_id))
                        continue

                current_fp = repair_error_candidate_fingerprint(error_text)
                previous_fp = repair_error_candidate_fingerprint(previous_error)
                same_rejection = bool(
                    current_fp
                    and previous_fp
                    and current_fp == previous_fp
                    and repair_error_reason(error_text) == repair_error_reason(previous_error)
                )
                # Expanded window получает ровно один provider attempt: если он не прошел validation, дальше не жжем RPD.
                expanded_alignment_failed = debt_kind == 'alignment' and alignment_expanded_already
                expanded_missing_failed = debt_kind == 'missing' and missing_expanded_already
                stubborn_alignment = debt_kind == 'alignment' and not expanded_already and attempts_before >= 1 and same_rejection
                contamination_retry_exhausted = error_text.startswith('CROSS_ITEM_CONTAMINATION_SUSPECTED') and attempts >= 2
                status = 'failed' if (
                    error_text.startswith('INTERNAL_SCOPE_MISMATCH')
                    or contamination_retry_exhausted
                    or expanded_alignment_failed
                    or expanded_missing_failed
                    or stubborn_alignment
                    or attempts >= 3
                ) else 'pending'
                stored_error = error_text
                if expanded_alignment_failed:
                    stored_error = f'EXPANDED_ALIGNMENT_FAILED: {repair_error_reason(error_text)}'
                    expanded_alignment_failed_ids.append(str(debt_id))
                elif expanded_missing_failed:
                    stored_error = f'EXPANDED_MISSING_FAILED: {repair_error_reason(error_text)}'
                    expanded_missing_failed_ids.append(str(debt_id))
                elif stubborn_alignment:
                    stored_error = f'STUBBORN_ALIGNMENT_UNCHANGED_AFTER_RETRY: {repair_error_reason(error_text)} [candidate_fp:{current_fp}]'
                    stubborn_failed_ids.append(str(debt_id))
                if status == 'failed':
                    terminal_failed_ids.append(str(debt_id))
                conn.execute(
                    "UPDATE translation_debts SET status = ?, worker_id = NULL, attempts = ?, updated_at = ?, error = ? WHERE debt_id = ?",
                    (status, attempts, now, stored_error, debt_id),
                )
            requeued = 0
            for parent_id in parent_ids:
                active = conn.execute("SELECT 1 FROM translation_debts WHERE parent_task_id = ? AND status IN ('pending','in_progress') LIMIT 1", (parent_id,)).fetchone()
                if active:
                    continue
                cursor = conn.execute("UPDATE tasks SET status = 'pending', worker_id = NULL, priority = 1 WHERE task_id = ? AND status = 'held'", (parent_id,))
                requeued += cursor.rowcount
        if parent_ids:
            self._safe_request_ui_update()
        return {
            'accepted': len(accepted),
            'errors': len(errors),
            'pending_retry': max(0, len(errors) - len(terminal_failed_ids)),
            'terminal_failed': len(terminal_failed_ids),
            'terminal_failed_ids': terminal_failed_ids,
            'stubborn_alignment_failed': len(stubborn_failed_ids),
            'stubborn_alignment_failed_ids': stubborn_failed_ids,
            'alignment_window_expanded': len(expanded_alignment_ids),
            'alignment_window_expanded_ids': expanded_alignment_ids,
            'expanded_alignment_failed': len(expanded_alignment_failed_ids),
            'expanded_alignment_failed_ids': expanded_alignment_failed_ids,
            'missing_window_expanded': len(expanded_missing_ids),
            'missing_window_expanded_ids': expanded_missing_ids,
            'expanded_missing_failed': len(expanded_missing_failed_ids),
            'expanded_missing_failed_ids': expanded_missing_failed_ids,
            # Legacy key сохранен для совместимости диагностик/tests. Семантически это local finalize queue.
            'parents_requeued': requeued,
            'parents_local_finalize': requeued,
        }


    def get_translation_debt_results(self, parent_task_id: str | uuid.UUID) -> dict:
        # Возвращает completed debt results и terminal failures для deterministic resume без нового translation call.
        with self._get_read_only_conn() as conn:
            rows = conn.execute("SELECT debt_id, debt_kind, job_id, payload_json, result_json, status, error FROM translation_debts WHERE parent_task_id = ? ORDER BY created_at, debt_id", (str(parent_task_id),)).fetchall()
        completed = []
        failed = []
        for row in rows:
            payload = json.loads(row['payload_json']) if row['payload_json'] else {}
            if row['status'] == 'completed' and row['result_json']:
                result = json.loads(row['result_json'])
                result['debt_id'] = row['debt_id']
                result['job_id'] = row['job_id']
                result['payload'] = payload
                completed.append(result)
            elif row['status'] == 'failed':
                failed.append({'debt_id': row['debt_id'], 'debt_kind': row['debt_kind'], 'job_id': row['job_id'], 'payload': payload, 'error': row['error']})
        return {'completed': completed, 'failed': failed, 'total': len(rows)}

