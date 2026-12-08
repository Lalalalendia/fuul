from __future__ import annotations

import math
import time


class RecoveryOperations:
    def reset_deferred_recovery_policy(self, config: dict | None = None) -> None:
        # Сбрасывает session-local policy: main translation -> safety flushes -> final drain.
        cfg = dict(config or {})
        with self._recovery_policy_lock:
            self._recovery_policy_session_id = str(self.session_id or '')
            self._recovery_policy = {
                'enabled': bool(cfg.get('enabled', False)),
                'high_water': max(1, int(cfg.get('high_water', 240) or 240)),
                'low_water': max(0, int(cfg.get('low_water', 60) or 0)),
                'translation_interval': max(0, int(cfg.get('translation_interval', 75) or 0)),
                'max_age_seconds': max(0.0, float(cfg.get('max_age_seconds', 1800.0) or 0.0)),
                'rpd_ratio': min(1.0, max(0.0, float(cfg.get('rpd_ratio', 0.15) or 0.0))),
                'max_packs': max(1, int(cfg.get('max_packs', 12) or 1)),
            }
            if self._recovery_policy['low_water'] >= self._recovery_policy['high_water']:
                self._recovery_policy['low_water'] = max(0, self._recovery_policy['high_water'] // 4)
            self._recovery_primary_progress = 0
            self._recovery_last_flush_progress = 0
            self._recovery_safety_active = False
            self._recovery_safety_owner = None
            self._recovery_safety_target = 0
            self._recovery_safety_pack_budget = 0
            self._recovery_safety_packs_used = 0
            self._recovery_safety_reason = ''
            self._recovery_final_announced = False
        self._notify_work_change()


    def deferred_recovery_enabled(self) -> bool:
        # Small read-only hook for worker fail-safe logic.
        with self._recovery_policy_lock:
            return bool(self._recovery_policy.get('enabled'))


    @staticmethod
    def _primary_translation_units(payload) -> int:
        # Считает прогресс книги без повторного учета recovery-checkpoint parent.
        if not isinstance(payload, (list, tuple)) or not payload:
            return 0
        task_type = str(payload[0] or '')
        if task_type == 'epub':
            metadata = payload[3] if len(payload) > 3 and isinstance(payload[3], dict) else {}
            return 0 if isinstance(metadata.get('recovery_checkpoint'), dict) else 1
        if task_type == 'epub_batch':
            chapters = payload[2] if len(payload) > 2 and isinstance(payload[2], (list, tuple)) else ()
            return max(1, len(chapters))
        if task_type == 'raw_text_translation':
            return 1
        # epub_chunk is a fragment of one chapter; high-water/age protection still
        # covers chunk-heavy books without artificially counting each chunk as a chapter.
        return 0


    def note_primary_translation_progress(self, payload=None, *, units: int | None = None) -> int:
        # Updates one session-wide progress counter used only by the safety trigger.
        if units is None:
            units = self._primary_translation_units(payload)
        units = max(0, int(units or 0))
        if units <= 0:
            return 0
        with self._recovery_policy_lock:
            self._recovery_primary_progress += units
            current = self._recovery_primary_progress
        self._notify_work_change()
        return current


    def has_active_primary_translation_tasks(self) -> bool:
        # Cached by queue work revision: held debt parents are intentionally excluded.
        with self._work_waiters_lock:
            revision = self._work_revision
        with self._recovery_policy_lock:
            if self._primary_work_cache_revision == revision:
                return bool(self._primary_work_cache_value)
        with self._get_read_only_conn() as conn:
            row = conn.execute(
                """
                SELECT 1 FROM tasks
                WHERE status IN ('pending', 'in_progress')
                  AND task_type IN ('epub', 'epub_batch', 'epub_chunk', 'raw_text_translation')
                  AND payload NOT LIKE '%\"recovery_checkpoint\"%'
                LIMIT 1
                """
            ).fetchone()
        value = row is not None
        if not value and self.bus and hasattr(self.bus, '_data_store'):
            # Managed/autorun sessions can have short gaps between produced
            # translation batches.  Do not mistake such a gap for the final
            # drain boundary while the orchestrator explicitly says it is active.
            for key in self.bus._data_store.keys():
                if key.startswith('managed_session_active_') and self.bus.get_data(key) is True:
                    value = True
                    break
        with self._recovery_policy_lock:
            self._primary_work_cache_revision = revision
            self._primary_work_cache_value = value
        return value


    def has_executable_work(self) -> bool:
        # Used by engine replacement logic so a debt-only final drain can launch fresh workers.
        with self._get_read_only_conn() as conn:
            if conn.execute("SELECT 1 FROM tasks WHERE status = 'pending' LIMIT 1").fetchone():
                return True
            if conn.execute("SELECT 1 FROM translation_debts WHERE status = 'pending' LIMIT 1").fetchone():
                return True
        return False


    def recovery_policy_decision(
        self,
        worker_id: str,
        summary: dict | None = None,
        *,
        remaining_requests: int | None = None,
        now: float | None = None,
    ) -> dict:
        # Central authority for deferred recovery.  Only one worker runs a safety
        # flush; final drain is parallel again and uses the normal debt packer.
        summary = dict(summary or {})
        pending = max(0, int(summary.get('pending_count', 0) or 0))
        if pending <= 0:
            with self._recovery_policy_lock:
                if self._recovery_safety_active:
                    self._recovery_last_flush_progress = self._recovery_primary_progress
                self._recovery_safety_active = False
                self._recovery_safety_owner = None
                self._recovery_safety_packs_used = 0
                self._recovery_safety_pack_budget = 0
                self._recovery_safety_reason = ''
            return {'process': False, 'mode': 'idle', 'pending_count': 0}

        with self._recovery_policy_lock:
            policy = dict(self._recovery_policy)
        if not policy.get('enabled'):
            return {'process': True, 'mode': 'legacy', 'pending_count': pending}

        main_active = self.has_active_primary_translation_tasks()
        if not main_active:
            announcement = None
            with self._recovery_policy_lock:
                self._recovery_safety_active = False
                self._recovery_safety_owner = None
                if not self._recovery_final_announced:
                    self._recovery_final_announced = True
                    announcement = (
                        f"[RECOVERY-FINAL] Основной перевод завершен; начинаю финальный recovery drain. "
                        f"pending={pending}."
                    )
            return {
                'process': True,
                'mode': 'final',
                'pending_count': pending,
                'announcement': announcement,
            }

        ts = time.time() if now is None else float(now)
        oldest_created = summary.get('oldest_pending_created_at')
        try:
            oldest_age = max(0.0, ts - float(oldest_created)) if oldest_created is not None else 0.0
        except (TypeError, ValueError):
            oldest_age = 0.0

        announcement = None
        finish_announcement = None
        with self._recovery_policy_lock:
            progress_since_flush = max(0, self._recovery_primary_progress - self._recovery_last_flush_progress)

            if self._recovery_safety_active:
                target = max(0, int(self._recovery_safety_target or 0))
                budget_exhausted = (
                    self._recovery_safety_pack_budget > 0
                    and self._recovery_safety_packs_used >= self._recovery_safety_pack_budget
                )
                if pending <= target or budget_exhausted:
                    reason = 'low-water' if pending <= target else 'RPD safety budget'
                    finish_announcement = (
                        f"[RECOVERY-SAFETY] Промежуточный drain завершен ({reason}): "
                        f"pending={pending}, packs={self._recovery_safety_packs_used}/{self._recovery_safety_pack_budget or '∞'}. "
                        "Возвращаю приоритет основному переводу."
                    )
                    self._recovery_last_flush_progress = self._recovery_primary_progress
                    self._recovery_safety_active = False
                    self._recovery_safety_owner = None
                    self._recovery_safety_packs_used = 0
                    self._recovery_safety_pack_budget = 0
                    self._recovery_safety_reason = ''
                    return {
                        'process': False,
                        'mode': 'deferred',
                        'pending_count': pending,
                        'announcement': finish_announcement,
                        'oldest_age_seconds': oldest_age,
                    }
                owner = self._recovery_safety_owner
                if owner is None:
                    self._recovery_safety_owner = str(worker_id)
                    owner = str(worker_id)
                return {
                    'process': owner == str(worker_id),
                    'mode': 'safety',
                    'pending_count': pending,
                    'reason': self._recovery_safety_reason,
                    'oldest_age_seconds': oldest_age,
                    'pack_budget': self._recovery_safety_pack_budget,
                    'packs_used': self._recovery_safety_packs_used,
                }

            trigger = ''
            target = 0
            if pending >= int(policy['high_water']):
                trigger = f"high-water {pending}>={policy['high_water']}"
                target = int(policy['low_water'])
            elif int(policy['translation_interval']) > 0 and progress_since_flush >= int(policy['translation_interval']):
                trigger = f"{progress_since_flush} translated chapters since recovery"
                target = 0
            elif float(policy['max_age_seconds']) > 0 and oldest_age >= float(policy['max_age_seconds']):
                trigger = f"oldest debt {int(oldest_age)}s"
                target = 0

            if not trigger:
                return {
                    'process': False,
                    'mode': 'deferred',
                    'pending_count': pending,
                    'progress_since_flush': progress_since_flush,
                    'oldest_age_seconds': oldest_age,
                }

            available = max(0, int(remaining_requests or 0)) if remaining_requests is not None else 0
            ratio_budget = int(math.ceil(available * float(policy['rpd_ratio']))) if available > 0 else 1
            pack_budget = max(1, min(int(policy['max_packs']), ratio_budget))
            self._recovery_safety_active = True
            self._recovery_safety_owner = str(worker_id)
            self._recovery_safety_target = target
            self._recovery_safety_pack_budget = pack_budget
            self._recovery_safety_packs_used = 0
            self._recovery_safety_reason = trigger
            announcement = (
                f"[RECOVERY-SAFETY] Страховочный drain: {trigger}; pending={pending}, target={target}, "
                f"budget={pack_budget} pack(s). Остальные workers продолжают основной перевод."
            )
            return {
                'process': True,
                'mode': 'safety',
                'pending_count': pending,
                'reason': trigger,
                'announcement': announcement,
                'oldest_age_seconds': oldest_age,
                'pack_budget': pack_budget,
                'packs_used': 0,
            }


    def note_recovery_pack_started(self, worker_id: str, mode: str) -> None:
        # Counts provider packs only for the bounded intermediate safety window.
        if mode != 'safety':
            return
        with self._recovery_policy_lock:
            if self._recovery_safety_active and self._recovery_safety_owner == str(worker_id):
                self._recovery_safety_packs_used += 1

