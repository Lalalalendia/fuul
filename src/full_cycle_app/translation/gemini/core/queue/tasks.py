from __future__ import annotations

from pathlib import Path
from .helpers import _decode_payload
from .helpers import _encode_payload
from .helpers import _glossary_task_phase
from .helpers import _task_type_from_payload
import hashlib
import io
import json
import os
import sqlite3
import tempfile
import time
import uuid


class TasksOperations:
    def rescue_task_by_worker_id(self, worker_id: str):
        # Возвращает owned task/debt work указанного worker в pending без потери durable recovery state.
        rescued_count = 0
        rescued_debts = 0
        tasks_to_rescue = []
        with self._get_write_conn(debt_changed=True) as conn:
            cursor = conn.execute("SELECT task_id, payload FROM tasks WHERE worker_id = ? AND status = 'in_progress'", (worker_id,))
            tasks_to_rescue = cursor.fetchall()
            if tasks_to_rescue:
                update_cursor = conn.execute(
                    """
                    UPDATE tasks
                    SET status = 'pending', priority = 0, worker_id = NULL,
                        sequence = (SELECT COALESCE(MIN(sequence), 0) - 1 FROM tasks)
                    WHERE worker_id = ? AND status = 'in_progress'
                    """,
                    (worker_id,),
                )
                rescued_count = update_cursor.rowcount
            debt_cursor = conn.execute(
                "UPDATE translation_debts SET status = 'pending', worker_id = NULL, updated_at = ? WHERE worker_id = ? AND status = 'in_progress'",
                (time.time(), worker_id),
            )
            rescued_debts = debt_cursor.rowcount
        if rescued_count or rescued_debts:
            self._log(f"[TASK MANAGER RESCUE] Worker …{worker_id[-4:]}: tasks={rescued_count}, debt_jobs={rescued_debts} возвращены в pending.")
            for task_row in tasks_to_rescue:
                try:
                    payload = _decode_payload(task_row['payload'])
                    self._log(f"    - Задача '{self._get_task_display_name(payload)}' спасена и возвращена в НАЧАЛО очереди.")
                except (json.JSONDecodeError, IndexError, TypeError):
                    self._log(f"    - Задача с ID {task_row['task_id']} спасена.")
            self._safe_request_ui_update()
            return True
        return False


    def _normalize_payload(self, payload: tuple) -> tuple:
        # and is deliberately not required here; this avoids global monkey-patching of open/os.path/sqlite3.
        if len(payload) <= 1:
            return payload
        file_data = payload[1]
        if isinstance(file_data, str):
            return payload
        if not isinstance(file_data, io.BytesIO):
            return payload

        # BytesIO payloads cannot be serialized into the SQLite JSON queue. Materialize them once into the
        # process temp directory using a content hash; ordinary EPUB path payloads never enter this branch.
        position = file_data.tell()
        try:
            file_data.seek(0)
            data = file_data.read()
        finally:
            file_data.seek(position)
        digest = hashlib.sha256(data).hexdigest()
        cached = self._materialized_bytes_cache.get(digest)
        if cached and os.path.exists(cached):
            materialized = cached
        else:
            root = Path(tempfile.gettempdir()) / "full_cycle_app_task_payloads"
            root.mkdir(parents=True, exist_ok=True)
            target = root / f"{digest}.tmp"
            if not target.exists():
                target.write_bytes(data)
            materialized = str(target)
            self._materialized_bytes_cache[digest] = materialized
        return (payload[0], materialized) + payload[2:]


    def _deduplicate_initial_translation_payloads(self, tasks_payloads: list) -> tuple[list, int]:
        # Убирает повторное назначение одной EPUB-главы до виртуализации payload в стартовой single/batch очереди.
        deduplicated = []
        seen_chapters = set()
        dropped = 0
        for task_payload in tasks_payloads or []:
            if not task_payload:
                continue
            payload = tuple(task_payload) if isinstance(task_payload, list) else task_payload
            task_type = payload[0]
            if task_type == 'epub' and len(payload) > 2:
                chapter_key = (str(payload[1]).replace('\\', '/'), str(payload[2]).replace('\\', '/'))
                if chapter_key in seen_chapters:
                    dropped += 1
                    continue
                seen_chapters.add(chapter_key)
            elif task_type == 'epub_batch' and len(payload) > 2:
                unique_chapters = []
                for chapter in payload[2]:
                    chapter_key = (str(payload[1]).replace('\\', '/'), str(chapter).replace('\\', '/'))
                    if chapter_key in seen_chapters:
                        dropped += 1
                        continue
                    seen_chapters.add(chapter_key)
                    unique_chapters.append(chapter)
                if not unique_chapters:
                    continue
                payload = tuple(payload[:2]) + (unique_chapters,) + tuple(payload[3:])
            deduplicated.append(self._normalize_payload(payload))
        return deduplicated, dropped


    def add_priority_tasks(self, tasks: list, parent_history: dict = None):
        # Добавляет priority-задачи через единый JSON codec очереди.
        """Добавляет задачи в НАЧАЛО очереди (высокий priority)."""
        # --- ЭТАП 1: Подготовка данных (вне транзакции) ---
        tasks_to_insert = []
        all_errors_to_insert = [] # <-- Единый список для ВСЕХ ошибок
        for task in tasks:
            task_id_str = str(uuid.uuid4())
            payload = self._normalize_payload(task)
            tasks_to_insert.append((
                task_id_str, 
                _encode_payload(payload), 
                'pending', 
                1, # priority
                time.time(), # sequence
                _task_type_from_payload(payload),
            ))
            if parent_history:
                # Добавляем ошибки для ЭТОЙ задачи в ОБЩИЙ список
                for error_type, count in parent_history.get('errors', {}).items():
                    for _ in range(count):
                        all_errors_to_insert.append((task_id_str, error_type, time.time()))
        # --- ЭТАП 2: Атомарная запись в БД (внутри транзакции) ---
        if tasks_to_insert: # Проверяем, есть ли вообще что добавлять
            with self._get_write_conn() as conn:
                # Сначала вставляем родительские задачи
                conn.executemany(
                    "INSERT OR IGNORE INTO tasks (task_id, payload, status, priority, sequence, task_type) VALUES (?, ?, ?, ?, ?, ?)",
                    tasks_to_insert
                )
                # Затем вставляем всю историю ошибок
                if all_errors_to_insert:
                    conn.executemany(
                        "INSERT INTO task_errors (task_id, error_type, timestamp) VALUES (?, ?, ?)",
                        all_errors_to_insert
                    )
        # --- ЭТАП 3: Уведомление UI (вне транзакции) ---
        self._safe_request_ui_update()


    def has_held_tasks(self) -> bool:
        """Проверяет, есть ли в очереди 'замороженные' задачи."""
        with self._get_read_only_conn() as conn:
            cursor = conn.execute("SELECT 1 FROM tasks WHERE status = 'held' LIMIT 1")
            return cursor.fetchone() is not None


    def peek_next_held_task(self) -> tuple | None:
        # Возвращает следующую held-задачу без изменения ее состояния.
        """
        Возвращает (id, payload) следующей 'замороженной' задачи, НЕ меняя ее статус.
        """
        with self._get_read_only_conn() as conn:
            cursor = conn.execute(
                "SELECT task_id, payload FROM tasks WHERE status = 'held' ORDER BY sequence ASC LIMIT 1"
            )
            row = cursor.fetchone()
            if row:
                task_id = uuid.UUID(row['task_id'])
                payload = _decode_payload(row['payload'])
                return (task_id, payload)
        return None


    def promote_held_task(self, task_id: uuid.UUID, new_payload: tuple):
        # Переводит только held-задачу обратно в pending без сохранения старого worker owner.
        with self._get_write_conn() as conn:
            task_info = self._transition_task_in_conn(
                conn,
                task_id,
                expected_statuses=('held',),
                new_status='pending',
                clear_worker=True,
                new_payload=new_payload,
                new_priority=1,
            )
        if task_info:
            self._safe_request_ui_update()
        return task_info


    def add_pending_tasks(self, tasks: list):
        # Добавляет pending-задачи через единый JSON codec очереди.
        with self._get_write_conn() as conn:
            cursor = conn.execute("SELECT MAX(sequence) FROM tasks WHERE status = 'pending'")
            max_seq_row = cursor.fetchone()
            max_seq = max_seq_row[0] if max_seq_row else None
            start_seq = 0 if max_seq is None else max_seq + 1
            tasks_to_insert = []
            for i, task in enumerate(tasks):
                task_id = uuid.uuid4()
                payload = self._normalize_payload(task)
                tasks_to_insert.append((str(task_id), _encode_payload(payload), 'pending', start_seq + i, _task_type_from_payload(payload)))
            conn.executemany("INSERT OR IGNORE INTO tasks (task_id, payload, status, sequence, task_type) VALUES (?, ?, ?, ?, ?)", tasks_to_insert)
        self._safe_request_ui_update()


    def get_next_task(self, worker_id: str, *, include_request_cost: bool = False) -> tuple | None:
        # Атомарно claim-ит pending task и при запросе возвращает materialized preflight request-cost тем же чтением.
        request_cost = 1
        with self._get_write_conn() as conn:
            row = conn.execute(
                "SELECT task_id, estimated_request_cost FROM tasks WHERE status = 'pending' ORDER BY priority DESC, sequence ASC LIMIT 1"
            ).fetchone()
            if not row:
                task_for_work = None
            else:
                request_cost = max(1, int(row['estimated_request_cost'] or 1))
                task_for_work = self._transition_task_in_conn(
                    conn,
                    row['task_id'],
                    expected_statuses=('pending',),
                    new_status='in_progress',
                    new_worker_id=worker_id,
                )
        if task_for_work:
            self._log(f"[TASK] →→ Задача '{self._get_task_display_name(task_for_work[1])}' отдана ключу …{worker_id[-4:]} в работу.")
            self._safe_request_ui_update()
            if include_request_cost:
                return task_for_work + (request_cost,)
        return task_for_work


    def set_task_request_costs(self, request_costs: dict[str, int]) -> int:
        # Материализует deterministic preflight request-cost для уже построенных task IDs одной транзакцией.
        rows = [
            (max(1, int(cost or 1)), str(task_id))
            for task_id, cost in (request_costs or {}).items()
            if task_id
        ]
        if not rows:
            return 0
        with self._get_write_conn() as conn:
            conn.executemany(
                "UPDATE tasks SET estimated_request_cost = ? WHERE task_id = ?",
                rows,
            )
        return len(rows)


    def _transition_task_in_conn(
        self,
        conn: sqlite3.Connection,
        task_id: uuid.UUID | str,
        *,
        expected_statuses: tuple[str, ...] = (),
        expected_worker_id: str | None = None,
        new_status: str | None = None,
        new_worker_id: str | None = None,
        clear_worker: bool = False,
        new_payload: tuple | None = None,
        new_priority: int | None = None,
        new_sequence: int | None = None,
    ) -> tuple | None:
        # Выполняет одну условную state-transition внутри уже открытой writer-транзакции.
        task_id_str = str(task_id)
        row = conn.execute("SELECT payload FROM tasks WHERE task_id = ?", (task_id_str,)).fetchone()
        if not row:
            return None
        updates = []
        params = []
        if new_status is not None:
            updates.append("status = ?")
            params.append(new_status)
        if clear_worker:
            updates.append("worker_id = NULL")
        elif new_worker_id is not None:
            updates.append("worker_id = ?")
            params.append(new_worker_id)
        encoded_new_payload = None
        if new_payload is not None:
            encoded_new_payload = _encode_payload(new_payload)
            updates.append("payload = ?")
            params.append(encoded_new_payload)
            updates.append("task_type = ?")
            params.append(_task_type_from_payload(new_payload))
        if new_priority is not None:
            updates.append("priority = ?")
            params.append(new_priority)
        if new_sequence is not None:
            updates.append("sequence = ?")
            params.append(new_sequence)
        if not updates:
            return None
        where_clauses = ["task_id = ?"]
        where_params = [task_id_str]
        if expected_statuses:
            placeholders = ','.join('?' for _ in expected_statuses)
            where_clauses.append(f"status IN ({placeholders})")
            where_params.extend(expected_statuses)
        if expected_worker_id is not None:
            where_clauses.append("worker_id = ?")
            where_params.append(expected_worker_id)
        cursor = conn.execute(
            f"UPDATE tasks SET {', '.join(updates)} WHERE {' AND '.join(where_clauses)}",
            tuple(params + where_params)
        )
        if cursor.rowcount != 1:
            return None
        payload = _decode_payload(encoded_new_payload if encoded_new_payload is not None else row['payload'])
        return (uuid.UUID(task_id_str), payload)


    def task_done(self, worker_id: str, task_info: tuple, glossary_canonization_batch_size: int | None = None):
        # Завершает задачу только текущим owner; UI_ACTION остается явным административным путем.
        glossary_transition = None
        with self._get_write_conn() as conn:
            if worker_id == 'UI_ACTION':
                info = self._transition_task_in_conn(
                    conn,
                    task_info[0],
                    expected_statuses=('pending', 'held', 'failed'),
                    new_status='completed',
                    new_worker_id=worker_id,
                )
            else:
                info = self._transition_task_in_conn(
                    conn,
                    task_info[0],
                    expected_statuses=('in_progress',),
                    expected_worker_id=worker_id,
                    new_status='completed',
                    new_worker_id=worker_id,
                )
            if info and _glossary_task_phase(task_info[1]) == 'discovery':
                glossary_transition = self._enqueue_glossary_canonization_if_ready_in_conn(
                    conn, glossary_canonization_batch_size or 50
                )
        if info:
            self._log(f"[TASK] ✅ Задача '{self._get_task_display_name(info[1])}' выполнена.")
            self.note_primary_translation_progress(info[1])
            self._announce_glossary_phase_transition(glossary_transition)
            self._safe_request_ui_update()
            return True
        return False


    def task_done_with_content(self, worker_id: str, task_info: tuple, translated_content: str, provider_id: str):
        # Коммитит completion и chunk result только если worker все еще владеет in-progress задачей.
        task_id_str = str(task_info[0])
        success = False
        stale = False
        try:
            with self._get_write_conn() as conn:
                info = self._transition_task_in_conn(
                    conn,
                    task_info[0],
                    expected_statuses=('in_progress',),
                    expected_worker_id=worker_id,
                    new_status='completed',
                    new_worker_id=worker_id,
                )
                if not info:
                    stale = True
                else:
                    conn.execute(
                        "INSERT OR REPLACE INTO chunk_results (task_id, translated_content, provider_id) VALUES (?, ?, ?)",
                        (task_id_str, translated_content, provider_id)
                    )
                    success = True
        except sqlite3.Error as e:
            self._log(f"[DB ERROR] Ошибка при сохранении результата для задачи {task_id_str}: {e}")
        if stale:
            self._log(f"[TASK STALE] Результат задачи {task_id_str} отклонен: worker …{worker_id[-4:]} больше не владеет задачей.")
            return False
        if not success:
            self.task_failed_permanently(worker_id, task_info)
            return False
        self._log(f"[TASK] ✅ Задача '{self._get_task_display_name(task_info[1])}' ({provider_id}) выполнена и результат сохранен.")
        self.note_primary_translation_progress(task_info[1])
        self._safe_request_ui_update()
        return True


    def replace_batch_with_results(self, original_batch_task_id: str, epub_path: str, successful_chapters: list, failed_chapters: list, worker_id: str):
        # Применяет batch-result только пока исходной in-progress задачей владеет тот же worker.
        with self._get_write_conn() as conn:
            source_row = conn.execute(
                "SELECT 1 FROM tasks WHERE task_id = ? AND status = 'in_progress' AND worker_id = ?",
                (original_batch_task_id, worker_id)
            ).fetchone()
            if not source_row:
                return False
            if successful_chapters:
                completed_tasks_to_insert = [
                    (str(uuid.uuid4()), _encode_payload(('epub', epub_path, chapter)), 'completed', 'epub')
                    for chapter in successful_chapters
                ]
                conn.executemany(
                    "INSERT INTO tasks (task_id, payload, status, task_type) VALUES (?, ?, ?, ?)",
                    completed_tasks_to_insert,
                )
            if not failed_chapters:
                conn.execute(
                    "DELETE FROM tasks WHERE task_id = ? AND status = 'in_progress'",
                    (original_batch_task_id,)
                )
            else:
                if len(failed_chapters) == 1:
                    new_payload = ('epub', epub_path, failed_chapters[0])
                else:
                    new_payload = ('epub_batch', epub_path, tuple(failed_chapters))
                conn.execute(
                    "UPDATE tasks SET payload = ?, task_type = ? WHERE task_id = ? AND status = 'in_progress'",
                    (_encode_payload(new_payload), _task_type_from_payload(new_payload), original_batch_task_id)
                )
        if successful_chapters:
            for chapter in successful_chapters:
                display_name = self._get_task_display_name(('epub', epub_path, chapter))
                self._log(f"[TASK] ✅ Задача '{display_name}' выполнена.")
            self.note_primary_translation_progress(units=len(successful_chapters))
        self._safe_request_ui_update()
        return True


    def replace_chunks_with_chapter(self, chunk_task_ids: list, epub_path: str, original_chapter_path: str):
        # Заменяет полный chunk-набор и удаляет только точно совпавший failed parent, который он успешно заместил.
        if not chunk_task_ids:
            return False
        task_id_strs = [str(task_id) for task_id in chunk_task_ids]
        placeholders = ','.join('?' for _ in task_id_strs)
        with self._get_write_conn() as conn:
            completed_count = conn.execute(
                f"SELECT COUNT(*) FROM tasks WHERE task_id IN ({placeholders}) AND status = 'completed'",
                task_id_strs
            ).fetchone()[0]
            result_count = conn.execute(
                f"SELECT COUNT(*) FROM chunk_results WHERE task_id IN ({placeholders})",
                task_id_strs
            ).fetchone()[0]
            if completed_count != len(task_id_strs) or result_count != len(task_id_strs):
                return False
            superseded_parent_ids = []
            failed_rows = conn.execute(
                "SELECT task_id, payload FROM tasks WHERE status = 'failed'"
            ).fetchall()
            for row in failed_rows:
                try:
                    failed_payload = _decode_payload(row['payload'])
                except (json.JSONDecodeError, TypeError):
                    continue
                if (
                    len(failed_payload) >= 3
                    and failed_payload[0] == 'epub'
                    and failed_payload[1] == epub_path
                    and failed_payload[2] == original_chapter_path
                ):
                    superseded_parent_ids.append(row['task_id'])
            conn.execute(
                f"DELETE FROM tasks WHERE task_id IN ({placeholders}) AND status = 'completed'",
                task_id_strs
            )
            if superseded_parent_ids:
                parent_placeholders = ','.join('?' for _ in superseded_parent_ids)
                conn.execute(
                    f"DELETE FROM tasks WHERE task_id IN ({parent_placeholders}) AND status = 'failed'",
                    superseded_parent_ids,
                )
            new_task_id = str(uuid.uuid4())
            new_payload = ('epub', epub_path, original_chapter_path)
            max_seq_row = conn.execute("SELECT MAX(sequence) FROM tasks WHERE status = 'completed'").fetchone()
            max_seq = max_seq_row[0] if max_seq_row else None
            new_seq = 0 if max_seq is None else max_seq + 1
            conn.execute(
                "INSERT INTO tasks (task_id, payload, status, sequence, task_type) VALUES (?, ?, ?, ?, ?)",
                (new_task_id, _encode_payload(new_payload), 'completed', new_seq, _task_type_from_payload(new_payload))
            )
        parent_note = f"; удалено замещенных failed parent: {len(superseded_parent_ids)}" if superseded_parent_ids else ""
        self._log(f"[TASK MANAGER] {len(task_id_strs)} чанков для '{os.path.basename(original_chapter_path)}' успешно собраны и заменены одной задачей{parent_note}.")
        self._safe_request_ui_update()
        return True


    def task_failed_permanently(self, worker_id: str, task_info: tuple, glossary_canonization_batch_size: int | None = None):
        # Помечает failed только текущую in-progress задачу данного worker.
        glossary_transition = None
        with self._get_write_conn() as conn:
            updated = self._transition_task_in_conn(
                conn,
                task_info[0],
                expected_statuses=('in_progress',),
                expected_worker_id=worker_id,
                new_status='failed',
                new_worker_id=worker_id,
            )
            if updated and _glossary_task_phase(task_info[1]) == 'discovery':
                glossary_transition = self._enqueue_glossary_canonization_if_ready_in_conn(
                    conn, glossary_canonization_batch_size or 50
                )
        if updated:
            self._log(f"[TASK] ❌ Задача '{self._get_task_display_name(task_info[1])}' провалена.")
            self._announce_glossary_phase_transition(glossary_transition)
            self._safe_request_ui_update()
            return True
        return False


    def task_requeued(self, worker_id: str, task_info: tuple):
        # Возвращает owned in-progress задачу в начало pending и снимает worker ownership.
        with self._get_write_conn() as conn:
            min_seq_row = conn.execute("SELECT MIN(sequence) FROM tasks").fetchone()
            min_seq = min_seq_row[0] if min_seq_row and min_seq_row[0] is not None else 0
            updated = self._transition_task_in_conn(
                conn,
                task_info[0],
                expected_statuses=('in_progress',),
                expected_worker_id=worker_id,
                new_status='pending',
                clear_worker=True,
                new_priority=0,
                new_sequence=min_seq - 1,
            )
        if updated:
            self._log(f"[TASK] 🔄 Задача '{self._get_task_display_name(task_info[1])}' возвращена в НАЧАЛО очереди.")
            self._safe_request_ui_update()
            return True
        return False


    def task_requeued_for_retry(self, worker_id: str, task_info: tuple):
        # Возвращает owned in-progress задачу в priority pending и снимает worker ownership.
        payload = task_info[1]
        task_type = payload[0]
        payload_to_update = None if task_type == 'epub_batch' else payload
        with self._get_write_conn() as conn:
            updated = self._transition_task_in_conn(
                conn,
                task_info[0],
                expected_statuses=('in_progress',),
                expected_worker_id=worker_id,
                new_status='pending',
                clear_worker=True,
                new_payload=payload_to_update,
                new_priority=1,
            )
        if updated:
            self._log(f"[TASK] 🔄 Задача '{self._get_task_display_name(payload)}' возвращена для повтора.")
            self._safe_request_ui_update()
            return True
        return False


    def remove_tasks(self, task_ids: list) -> bool:
        """Атомарно удаляет список задач из очереди."""
        if not task_ids:
            return False
        # 1. Подготовка данных (вне транзакции) - как вы и сделали.
        task_id_strs = [str(tid) for tid in task_ids]
        placeholders = ','.join('?' for _ in task_id_strs)
        rowcount = 0
        # 2. Атомарное удаление (внутри транзакции)
        with self._get_write_conn() as conn:
            cursor = conn.execute(f"DELETE FROM tasks WHERE task_id IN ({placeholders})", task_id_strs)
            rowcount = cursor.rowcount
        # 3. Уведомление UI (после транзакции)
        if rowcount > 0:
            self._safe_request_ui_update()
        return rowcount > 0


    def clear_all_queues(self):
        # Очищает task/debt queue и инвалидирует cached debt scheduler snapshot.
        with self._get_write_conn(debt_changed=True) as conn:
            conn.execute("DELETE FROM tasks")
        self._safe_request_ui_update()

