from __future__ import annotations

from .worker import TaskDBWorker

from collections import Counter
from .helpers import _decode_payload
from .helpers import _encode_payload
from .helpers import _glossary_task_phase
from .helpers import _task_type_from_payload
from .helpers import _task_ui_projection
import json
import os
from PyQt6.QtCore import pyqtSlot
import re
import sqlite3
import time
import uuid


class StatusOperations:
    def get_execution_summary(self) -> dict:
        # Считает execution-state SQL-агрегацией по материализованному task_type без JSON decode всей очереди.
        with self._get_read_only_conn() as conn:
            task_rows = conn.execute(
                'SELECT status, task_type, COUNT(*) AS count FROM tasks GROUP BY status, task_type'
            ).fetchall()
            debt_rows = conn.execute(
                'SELECT debt_kind, status, COUNT(*) AS count FROM translation_debts GROUP BY debt_kind, status'
            ).fetchall()
        status_counts = {}
        translation_status_counts = {}
        repair_verify_status_counts = {}
        total_tasks = 0
        for row in task_rows:
            status = str(row['status'])
            task_type = str(row['task_type'] or 'unknown')
            count = int(row['count'] or 0)
            total_tasks += count
            status_counts[status] = status_counts.get(status, 0) + count
            target = repair_verify_status_counts if task_type == 'repair_verify_task' else translation_status_counts
            target[status] = target.get(status, 0) + count
        active = sum(status_counts.get(status, 0) for status in ('pending', 'in_progress', 'held'))
        debt_status_counts = {}
        debt_kind_counts = {}
        for row in debt_rows:
            debt_status_counts[row['status']] = debt_status_counts.get(row['status'], 0) + int(row['count'])
            debt_kind_counts[row['debt_kind']] = debt_kind_counts.get(row['debt_kind'], 0) + int(row['count'])
        return {
            'total_tasks': total_tasks,
            'completed_tasks': status_counts.get('completed', 0),
            'failed_tasks': status_counts.get('failed', 0),
            'active_tasks': active,
            'status_counts': status_counts,
            'translation_task_count': sum(translation_status_counts.values()),
            'translation_completed_count': translation_status_counts.get('completed', 0),
            'translation_failed_count': translation_status_counts.get('failed', 0),
            'repair_verify_task_count': sum(repair_verify_status_counts.values()),
            'repair_verify_completed_count': repair_verify_status_counts.get('completed', 0),
            'repair_verify_failed_count': repair_verify_status_counts.get('failed', 0),
            'translation_debt_count': sum(debt_status_counts.values()),
            'translation_debt_pending_count': debt_status_counts.get('pending', 0),
            'translation_debt_active_count': debt_status_counts.get('in_progress', 0),
            'translation_debt_completed_count': debt_status_counts.get('completed', 0),
            'translation_debt_failed_count': debt_status_counts.get('failed', 0),
            'translation_debt_by_kind': debt_kind_counts,
        }


    def get_chapter_execution_statuses(self, original_paths: list[str]) -> dict[str, str]:
        # Выводит durable chapter-level execution state, сворачивая batch/chunk tasks без двойного счета частей.
        requested = {str(path).replace('\\', '/').lstrip('/') for path in original_paths if path}
        states = {path: [] for path in requested}
        if not requested:
            return states
        with self._get_read_only_conn() as conn:
            rows = conn.execute('SELECT payload, status, sequence FROM tasks ORDER BY sequence, task_id').fetchall()
        for row in rows:
            try:
                payload = _decode_payload(row['payload'])
                task_type = payload[0] if payload else None
            except (json.JSONDecodeError, TypeError, IndexError):
                continue
            if task_type in {'epub', 'epub_chunk'} and len(payload) > 2:
                paths = [str(payload[2]).replace('\\', '/').lstrip('/')]
            elif task_type == 'epub_batch' and len(payload) > 2:
                paths = [str(path).replace('\\', '/').lstrip('/') for path in payload[2]]
            else:
                continue
            for chapter_path in paths:
                if chapter_path in requested:
                    states[chapter_path].append((task_type, row['status']))
        result = {}
        for chapter_path, entries in states.items():
            if any(task_type == 'epub' and status == 'completed' for task_type, status in entries):
                result[chapter_path] = 'completed'
            elif any(status in {'pending', 'in_progress', 'held'} for _, status in entries):
                result[chapter_path] = 'active'
            elif any(status == 'failed' for _, status in entries):
                result[chapter_path] = 'failed'
            elif entries and all(task_type == 'epub_chunk' and status == 'completed' for task_type, status in entries):
                result[chapter_path] = 'awaiting_assembly'
            elif any(status == 'completed' for _, status in entries):
                result[chapter_path] = 'completed'
            else:
                result[chapter_path] = 'missing'
        return result


    def is_finished(self) -> bool:
        # Считает session завершенной только когда нет normal tasks, durable recovery debt и managed work.
        """
        Главный критерий завершения сессии.
        Версия 5.0 ("Умный Судья"):
        Проверяет и БД (активные задачи), и Память (флаг управляемой сессии).
        Возвращает True, только если работы нет НИГДЕ.
        """
        # 1. Проверка флага управляемой сессии (в памяти)
        is_managed_active = False
        if self.bus and hasattr(self.bus, '_data_store'):
            for key in self.bus._data_store.keys():
                if key.startswith('managed_session_active_') and self.bus.get_data(key) is True:
                    is_managed_active = True
                    break
        # Если мы в управляемом режиме — мы НЕ закончили, пока флаг висит.
        # Даже если в базе пусто (оркестратор готовит следующую задачу).
        if is_managed_active:
            return False
        # 2. Проверка базы данных (только если флага нет)
        # Игнорируем 'held', так как в обычном режиме это остатки Dry Run,
        # а в управляемом мы бы вышли выше по флагу.
        with self._get_read_only_conn() as conn:
            cursor = conn.execute("SELECT 1 FROM tasks WHERE status IN ('pending', 'in_progress') LIMIT 1")
            has_active_tasks = cursor.fetchone() is not None
            has_active_debt = conn.execute("SELECT 1 FROM translation_debts WHERE status IN ('pending', 'in_progress') LIMIT 1").fetchone() is not None
        return not has_active_tasks and not has_active_debt


    @pyqtSlot()
    def _notify_ui_of_change(self):
        """
        СЛОТ, который выполняется в ГЛАВНОМ потоке.
        Безопасно запускает таймер для отложенного обновления кэша.
        """
        self._update_timer.start()


    def _safe_request_ui_update(self):
        """
        Безопасный метод для запроса обновления UI из ЛЮБОГО потока.
        Он просто испускает сигнал.
        """
        self._ui_update_requested.emit()


    def _trigger_cache_update(self):
        """Этот метод вызывается таймером и запускает фоновое обновление."""
        if self._is_updating_cache:
            # Do not lose the last state change. This race is common on the final
            # glossary/translation task: completion requests a refresh while an
            # older cache read is still in flight, so the stale ``in_progress``
            # snapshot used to remain in the UI forever.
            self._cache_update_pending = True
            return
        self._is_updating_cache = True
        self._cache_update_pending = False
        worker = TaskDBWorker(self._get_ui_state_list_background)
        worker.finished.connect(lambda: self._on_cache_updated(worker))
        self._cache_update_worker = worker
        worker.start()


    def get_ui_state_list(self) -> list:
        """Основной метод для UI. Возвращает кэш."""
        return self._ui_state_list_cache


    def _on_cache_updated(self, worker):
        # Публикует первый полный UI state, а затем только изменённые task-проекции и порядок id.
        """Слот, который вызывается по завершении фонового обновления кэша."""
        if hasattr(worker, 'result') and worker.result is not None:
            new_state = worker.result
            if new_state != self._ui_state_list_cache:
                previous_state = self._ui_state_list_cache
                previous_by_id = {str(item.get('task_id')): item for item in previous_state if isinstance(item, dict)}
                current_by_id = {str(item.get('task_id')): item for item in new_state if isinstance(item, dict)}
                self._ui_state_list_cache = new_state
                self._ui_state_revision += 1
                changed_task_ids = sorted(task_id for task_id, item in current_by_id.items() if previous_by_id.get(task_id) != item)
                removed_task_ids = sorted(set(previous_by_id) - set(current_by_id))
                status_counts = Counter(str(item.get('status') or '') for item in new_state if isinstance(item, dict))
                event_data = {
                    'revision': self._ui_state_revision,
                    'total_tasks': len(current_by_id),
                    'status_counts': dict(sorted(status_counts.items())),
                    'changed_task_ids': changed_task_ids,
                    'removed_task_ids': removed_task_ids,
                    'task_order': [str(item.get('task_id')) for item in new_state if isinstance(item, dict)],
                }
                if self._ui_state_revision == 1:
                    event_data['snapshot'] = self._ui_state_list_cache
                else:
                    event_data['changed_tasks'] = [current_by_id[task_id] for task_id in changed_task_ids]
                self._post_event('task_state_changed', event_data)
        rerun = bool(self._cache_update_pending)
        self._is_updating_cache = False
        self._cache_update_pending = False
        self._cache_update_worker = None
        if rerun:
            # We are back on the QObject/main thread here. Restarting the
            # debounce timer guarantees a fresh DB snapshot after the write that
            # happened during the previous read.
            self._update_timer.start()


    def _get_ui_state_list_background(self):
        # Собирает UI-state коротким read-сеансом вне writer critical section.
        """
        Этот метод выполняется в отдельном потоке и читает общую shared-memory базу напрямую.
        """
        ui_state_list = []
        with self._get_read_only_conn() as conn:
            try:
                # Все связанные SELECT выполняются на одном короткоживущем read connection.
                cursor = conn.execute("""
                    SELECT task_id, payload, status, priority, sequence FROM tasks
                    ORDER BY priority DESC, sequence ASC
                """)
                all_rows = cursor.fetchall()
                failed_task_ids = [row['task_id'] for row in all_rows if row['status'] == 'failed']
                error_histories = {}
                if failed_task_ids:
                    placeholders = ','.join('?' for _ in failed_task_ids)
                    error_cursor = conn.execute(
                        f"SELECT task_id, error_type, COUNT(*) as count FROM task_errors WHERE task_id IN ({placeholders}) GROUP BY task_id, error_type",
                        failed_task_ids
                    )
                    for row in error_cursor:
                        task_id = row['task_id']
                        if task_id not in error_histories:
                            error_histories[task_id] = {'total_count': 0, 'errors': {}}
                        error_histories[task_id]['errors'][row['error_type']] = row['count']
                        error_histories[task_id]['total_count'] += row['count']
            except Exception as e:
                print(f"[CRITICAL DB WORKER] Ошибка в _get_ui_state_list_background: {e}")
                return None
        # JSON/UI-преобразование выполняется уже после закрытия SQLite connection.
        for row in all_rows:
            task_id_str, payload_json, status = row['task_id'], row['payload'], row['status']
            payload = _decode_payload(payload_json)
            details = error_histories.get(task_id_str, {})
            ui_state_list.append(
                _task_ui_projection(
                    task_id_str,
                    payload,
                    status,
                    details,
                    row['sequence'],
                    priority=row['priority'],
                )
            )
        return ui_state_list


    def get_all_tasks_for_rebuild(self) -> list[tuple]:
        # Возвращает все задачи в логическом порядке через единый JSON codec очереди.
        """
        Возвращает АБСОЛЮТНО ВСЕ задачи из базы, независимо от их статуса,
        сохраняя при этом логический порядок. Используется для полной
        пересборки очереди. Формат: [(<uuid>, <payload>), ...].
        """
        with self._get_read_only_conn() as conn:
            cursor = conn.execute(
                """
                SELECT task_id, payload FROM tasks 
                ORDER BY priority DESC, sequence ASC
                """
            )
            tasks = []
            for row in cursor.fetchall():
                task_id = uuid.UUID(row['task_id'])
                payload = _decode_payload(row['payload'])
                tasks.append((task_id, payload))
            return tasks


    def record_failure(self, task_info: tuple, error_type: str):
        try:
            with self._get_write_conn() as conn:
                conn.execute("INSERT INTO task_errors (task_id, error_type, timestamp) VALUES (?, ?, ?)", (str(task_info[0]), error_type, time.time()))
        except sqlite3.IntegrityError:
            # [FIX] Игнорируем ошибку, если задача была удалена из базы
            # до того, как воркер успел сообщить о проблеме.
            pass
        self._safe_request_ui_update()


    def _get_task_display_name(self, task_payload: tuple) -> str:
        # Форматирует пользовательское имя translation и service quality-задачи без изменения payload.
        if not task_payload: return "Неизвестная задача"
        task_type = task_payload[0]
        try:
            if task_type == 'epub_chunk': return f"Часть #{task_payload[4]+1} из '{os.path.basename(str(task_payload[2]))}'"
            elif task_type == 'epub_batch':
                chapters = task_payload[2]
                if not chapters: return "Пустой пакет"
                def _extract_and_format_numbers(path_str: str) -> str:
                    filename = os.path.basename(str(path_str))
                    numbers = re.findall(r'\d+', filename)
                    return "_".join(numbers) if numbers else os.path.splitext(filename)[0]
                first_num_str = _extract_and_format_numbers(chapters[0])
                if len(chapters) > 1:
                    last_num_str = _extract_and_format_numbers(chapters[-1])
                    if first_num_str != last_num_str: return f'Пакет ("{first_num_str}" – "{last_num_str}")'
                return f'Пакет ("{first_num_str}")'
            elif task_type == 'epub': return f"Глава '{os.path.basename(str(task_payload[2]))}'"
            elif task_type == 'raw_text_translation': return f"✨ {task_payload[3]}" if len(task_payload) > 3 and task_payload[3] else "Прямой перевод"
            elif task_type == 'glossary_batch_task':
                phase = _glossary_task_phase(task_payload)
                if phase == 'discovery': return f"Поиск терминов в {len(task_payload[2])} главах"
                if phase == 'canonization': return f"Канонизация {len(task_payload[3].get('candidates', []))} терминов"
                return f"Пакет глоссария из {len(task_payload[2])} глав"
            elif task_type == 'chapter_context_task': return f"Контекст для {len(task_payload[2])} глав"
            elif task_type == 'repair_verify_task': return f"Проверка repair candidate #{task_payload[1]}"
        except (IndexError, TypeError): pass
        return f"Задача типа '{task_type}'"


    def release_held_tasks(self):
        """Возвращает ВСЕ 'замороженные' задачи обратно в 'pending'."""
        rowcount = 0
        with self._get_write_conn() as conn:
            cursor = conn.execute("UPDATE tasks SET status = 'pending' WHERE status = 'held'")
            # --- ЗАХВАТЫВАЕМ РЕЗУЛЬТАТ ВНУТРИ БЛОКА ---
            rowcount = cursor.rowcount
        # --- ИСПОЛЬЗУЕМ СОХРАНЕННОЕ ЗНАЧЕНИЕ СНАРУЖИ ---
        if rowcount > 0:
            self._log(f"[TASK] 'Разморожено' {rowcount} задач.")
            self._safe_request_ui_update()


    def hold_all_pending_tasks(self):
        """Перемещает все ожидающие задачи в 'held'."""
        rowcount = 0
        with self._get_write_conn() as conn:
            cursor = conn.execute("UPDATE tasks SET status = 'held' WHERE status = 'pending'")
            # --- ЗАХВАТЫВАЕМ РЕЗУЛЬТАТ ВНУТРИ БЛОКА ---
            rowcount = cursor.rowcount
        # --- ИСПОЛЬЗУЕМ СОХРАНЕННОЕ ЗНАЧЕНИЕ СНАРУЖИ ---
        if rowcount > 0:
            self._log(f"[TASK] స్త 'Заморожено' {rowcount} задач.")
            self._safe_request_ui_update()
        return rowcount


    def reanimate_tasks(self, task_ids: list[uuid.UUID]):
        # Реанимирует failed tasks, но не делает EPUB parent runnable одновременно с его живыми chunk descendants.
        if not task_ids: return False
        with self._get_write_conn() as conn:
            task_id_strs = [str(tid) for tid in task_ids]
            placeholders = ','.join('?' for _ in task_id_strs)
            failed_rows = conn.execute(
                f"SELECT task_id, payload FROM tasks WHERE task_id IN ({placeholders}) AND status = 'failed'",
                task_id_strs,
            ).fetchall()
            live_chunk_rows = conn.execute(
                "SELECT payload FROM tasks WHERE status IN ('pending', 'held', 'in_progress', 'completed') AND payload LIKE '%\"epub_chunk\"%'"
            ).fetchall()
            live_chunk_chapters = set()
            for row in live_chunk_rows:
                try:
                    payload = _decode_payload(row['payload'])
                except (json.JSONDecodeError, TypeError, ValueError):
                    continue
                if payload and payload[0] == 'epub_chunk' and len(payload) > 2:
                    live_chunk_chapters.add((str(payload[1]).replace('\\', '/'), str(payload[2]).replace('\\', '/')))
            blocked_ids = set()
            failed_ids_to_requeue = []
            for row in failed_rows:
                try:
                    payload = _decode_payload(row['payload'])
                except (json.JSONDecodeError, TypeError, ValueError):
                    payload = None
                chapter_key = None
                if payload and payload[0] == 'epub' and len(payload) > 2:
                    chapter_key = (str(payload[1]).replace('\\', '/'), str(payload[2]).replace('\\', '/'))
                if chapter_key in live_chunk_chapters:
                    blocked_ids.add(row['task_id'])
                    continue
                failed_ids_to_requeue.append(row['task_id'])
            error_clear_ids = [task_id for task_id in task_id_strs if task_id not in blocked_ids]
            if error_clear_ids:
                clear_placeholders = ','.join('?' for _ in error_clear_ids)
                conn.execute(f"DELETE FROM task_errors WHERE task_id IN ({clear_placeholders})", error_clear_ids)
            if failed_ids_to_requeue:
                cursor_seq = conn.execute("SELECT MIN(sequence) FROM tasks")
                min_seq_row = cursor_seq.fetchone()
                min_seq = min_seq_row[0] if min_seq_row and min_seq_row[0] is not None else 0
                for i, task_id in enumerate(failed_ids_to_requeue):
                    conn.execute(
                        "UPDATE tasks SET status = 'pending', priority = 0, worker_id = NULL, sequence = ? WHERE task_id = ?",
                        (min_seq - 1 - i, task_id)
                    )
            requeued_count = len(failed_ids_to_requeue)
            cleared_count = len(error_clear_ids) - requeued_count
            log_parts = []
            if cleared_count > 0: log_parts.append(f"Очищена история ошибок для {cleared_count} задач.")
            if requeued_count > 0: log_parts.append(f"Возвращено в НАЧАЛО очереди {requeued_count} проваленных задач.")
            if blocked_ids: log_parts.append(f"Пропущено EPUB parent с живыми chunk descendants: {len(blocked_ids)}.")
            if log_parts: self._log(f"[TASK MANAGER] Реанимация: {' '.join(log_parts)}")
        self._safe_request_ui_update()
        return True


    def get_failure_history(self, task_info: tuple) -> dict:
        """
        Получает историю ошибок для одной задачи.
        Версия 2.0: Захватывает данные внутри транзакции, обрабатывает снаружи.
        """
        task_id_str = str(task_info[0])
        history = {'total_count': 0, 'errors': {}}
        failes = [] # Инициализируем пустой список
        with self._get_read_only_conn() as conn:
            cursor = conn.execute(
                "SELECT error_type, COUNT(*) as count FROM task_errors WHERE task_id = ? GROUP BY error_type",
                (task_id_str,)
            )
            # --- ЗАХВАТЫВАЕМ ДАННЫЕ В ПРОСТОЙ СПИСОК ---
            failes = cursor.fetchall()
        # --- ОБРАБАТЫВАЕМ ДАННЫЕ ПОСЛЕ ЗАКРЫТИЯ СОЕДИНЕНИЯ ---
        for row in failes:
            # row['error_type'] и row['count'] теперь доступны безопасно
            history['errors'][row['error_type']] = row['count']
            history['total_count'] += row['count']
        return history


    def reorder_tasks(self, action: str, task_ids: list[uuid.UUID]):
        if not task_ids: return False
        with self._get_write_conn() as conn:
            cursor = conn.execute("""
                SELECT task_id, sequence 
                FROM tasks 
                WHERE status = 'pending' 
                ORDER BY priority DESC, sequence ASC
            """)
            all_pending = cursor.fetchall()
            if not all_pending: return False
            task_id_strs = [str(tid) for tid in task_ids]
            if action in ('top', 'bottom'):
                moved_tasks = [r for r in all_pending if r['task_id'] in task_id_strs]
                if not moved_tasks: return False
                remaining_tasks = [r for r in all_pending if r['task_id'] not in task_id_strs]
                new_order = moved_tasks + remaining_tasks if action == 'top' else remaining_tasks + moved_tasks
                for i, task_row in enumerate(new_order):
                    conn.execute("UPDATE tasks SET sequence = ?, priority = 0 WHERE task_id = ?", (i, task_row['task_id']))
            elif action in ('up', 'down'):
                all_pending_ids = [r['task_id'] for r in all_pending]
                valid_task_id_strs = [tid for tid in task_id_strs if tid in all_pending_ids]
                if not valid_task_id_strs: return False
                if action == 'up':
                    indices = sorted([all_pending_ids.index(tid) for tid in valid_task_id_strs])
                    for i in indices:
                        if i > 0: all_pending_ids.insert(i-1, all_pending_ids.pop(i))
                else:
                    indices = sorted([all_pending_ids.index(tid) for tid in valid_task_id_strs], reverse=True)
                    for i in indices:
                        if i < len(all_pending_ids) - 1: all_pending_ids.insert(i+1, all_pending_ids.pop(i))
                for i, task_id in enumerate(all_pending_ids):
                    conn.execute("UPDATE tasks SET sequence = ?, priority = 0 WHERE task_id = ?", (i, task_id))
            else: return False
        self._safe_request_ui_update()
        return True


    def duplicate_tasks(self, task_ids: list) -> bool:
        """
        Дублирует выбранные задачи, вставляя копии сразу после
        последнего из выбранных оригиналов. Версия 3.0 (прагматичная).
        """
        if not task_ids:
            return False
        # Подготовка данных, не требующих доступа к БД
        task_id_strs = [str(tid) for tid in task_ids]
        placeholders = ','.join('?' for _ in task_id_strs)
        with self._get_write_conn() as conn:
            # === НАЧАЛО ЕДИНОЙ АТОМАРНОЙ ОПЕРАЦИИ ===
            # 1. Получаем данные для дублирования
            cursor = conn.execute(
                f"SELECT payload, sequence, task_type FROM tasks WHERE task_id IN ({placeholders}) ORDER BY sequence ASC",
                task_id_strs
            )
            originals_to_duplicate = cursor.fetchall()
            if not originals_to_duplicate:
                # Если ничего не нашли, просто выходим. Транзакция закроется.
                return False
            # 2. Выполняем быстрые вычисления внутри транзакции
            num_duplicates = len(originals_to_duplicate)
            last_original_sequence = originals_to_duplicate[-1]['sequence']
            # 3. Готовим данные для вставки (тоже быстрая операция)
            tasks_to_insert = [
                (str(uuid.uuid4()), original_row['payload'], 'pending', last_original_sequence + 1 + i, original_row['task_type'])
                for i, original_row in enumerate(originals_to_duplicate)
            ]
            # 4. Выполняем обе операции записи
            conn.execute(
                "UPDATE tasks SET sequence = sequence + ? WHERE sequence > ?",
                (num_duplicates, last_original_sequence)
            )
            conn.executemany(
                "INSERT INTO tasks (task_id, payload, status, sequence, task_type) VALUES (?, ?, ?, ?, ?)",
                tasks_to_insert
            )
            # === КОНЕЦ АТОМАРНОЙ ОПЕРАЦИИ ===
        # Уведомляем UI только после успешного коммита
        self._safe_request_ui_update()
        return True


    def update_many(self, task_ids: list[uuid.UUID], new_status: str = None, new_priority: int = None):
        # Выполняет только безопасные bulk-переходы queue-state без захвата worker ownership.
        if not task_ids:
            return False
        if new_status not in (None, 'pending', 'held'):
            raise ValueError("update_many поддерживает только bulk-переходы в pending/held")
        task_id_strs = [str(tid) for tid in task_ids]
        updates = []
        params = []
        if new_status is not None:
            updates.append("status = ?")
            params.append(new_status)
            updates.append("worker_id = NULL")
        if new_priority is not None:
            updates.append("priority = ?")
            params.append(new_priority)
        if not updates:
            return False
        placeholders = ','.join('?' for _ in task_id_strs)
        query = f"UPDATE tasks SET {', '.join(updates)} WHERE task_id IN ({placeholders}) AND status != 'in_progress'"
        with self._get_write_conn() as conn:
            cursor = conn.execute(query, tuple(params + task_id_strs))
            changed = cursor.rowcount
        if changed:
            self._safe_request_ui_update()
        return changed > 0


    def has_pending_tasks(self) -> bool:
        """
        Проверяет, есть ли задачи в очереди или активна ли управляемая сессия.
        """
        # Сначала проверяем наличие задач со статусом 'pending' в самой БД
        with self._get_read_only_conn() as conn:
            cursor = conn.execute("SELECT 1 FROM tasks WHERE status = 'pending' LIMIT 1")
            if cursor.fetchone():
                return True
        # Если в БД задач нет, проверяем флаг управляемой сессии в шине событий
        if self.bus and hasattr(self.bus, '_data_store'):
            # Ищем любой ключ, начинающийся с 'managed_session_active_'
            for key in self.bus._data_store.keys():
                if key.startswith('managed_session_active_') and self.bus.get_data(key) is True:
                    return True
        return False


    def get_first_pending_task_payload(self) -> tuple | None:
        # Возвращает payload первой pending-задачи без claim.
        """
        Возвращает payload ПЕРВОЙ ожидающей задачи без извлечения ее из очереди.
        Возвращает None, если очередь пуста.
        """
        payload_json = None
        with self._get_read_only_conn() as conn:
            cursor = conn.execute(
                """
                SELECT payload FROM tasks
                WHERE status = 'pending'
                ORDER BY priority DESC, sequence ASC
                LIMIT 1
                """
            )
            row = cursor.fetchone()
            if row:
                # --- ЗАХВАТЫВАЕМ сырые данные ---
                payload_json = row['payload']
        # --- ОБРАБАТЫВАЕМ снаружи ---
        if payload_json:
            payload = _decode_payload(payload_json)
            return payload
        return None


    def hold_all_except_first(self):
        """
        Перемещает все ожидающие задачи в 'held', кроме самой первой.
        Используется для режима "пробного запуска".
        """
        updated_count = 0
        with self._get_write_conn() as conn: # Атомарная транзакция
            # 1. Находим ID первой задачи в очереди
            cursor = conn.execute(
                """
                SELECT task_id FROM tasks
                WHERE status = 'pending'
                ORDER BY priority DESC, sequence ASC
                LIMIT 1
                """
            )
            first_task_row = cursor.fetchone()
            if first_task_row:
                first_task_id = first_task_row['task_id']
                # 2. "Замораживаем" все остальные ожидающие задачи
                update_cursor = conn.execute(
                    "UPDATE tasks SET status = 'held' WHERE status = 'pending' AND task_id != ?",
                    (first_task_id,)
                )
                updated_count = update_cursor.rowcount
        # 3. Отправляем сигнал и лог ТОЛЬКО если что-то изменилось
        if updated_count > 0:
            self._log(f"[TASK] స్త 'Заморожено' {updated_count} задач для пробного запуска.")
            self._safe_request_ui_update()


    def get_all_pending_tasks(self) -> list[tuple]:
        # Возвращает pending/held задачи через единый JSON codec очереди.
        """
        Возвращает полный, упорядоченный список всех ожидающих задач.
        Формат: [(<uuid>, <payload>), ...].
        Включает задачи со статусами 'pending' и 'held'.
        """
        raw_rows = []
        with self._get_read_only_conn() as conn:
            cursor = conn.execute(
                """
                SELECT task_id, payload FROM tasks 
                WHERE status IN ('pending', 'held') 
                ORDER BY priority DESC, sequence ASC
                """
            )
            # --- ЗАХВАТ СЫРЫХ ДАННЫХ ---
            raw_rows = cursor.fetchall()
        # --- ОБРАБОТКА СНАРУЖИ ---
        tasks = []
        for row in raw_rows:
            try:
                task_id = uuid.UUID(row['task_id'])
                payload = _decode_payload(row['payload'])
                tasks.append((task_id, payload))
            except (json.JSONDecodeError, TypeError, ValueError) as e:
                # Добавим защиту на случай поврежденных данных в БД
                print(f"[TaskManager WARN] Не удалось обработать строку задачи из БД: {row}. Ошибка: {e}")
        return tasks


    def set_pending_tasks(self, tasks_payloads: list, initial_history: dict = None):
        # Полностью заменяет очередь и дедуплицирует стартовое назначение EPUB-глав.
        """Полностью заменяет все задачи, сохраняя optional initial failure history."""
        normalized_payloads, dropped_duplicates = self._deduplicate_initial_translation_payloads(tasks_payloads)
        tasks_to_insert = []
        errors_to_insert = []
        for i, payload in enumerate(normalized_payloads):
            task_id_str = str(uuid.uuid4())
            tasks_to_insert.append((task_id_str, _encode_payload(payload), 'pending', i, _task_type_from_payload(payload)))
            if initial_history:
                timestamp = time.time()
                for error_type, count in initial_history.get('errors', {}).items():
                    for _ in range(count):
                        errors_to_insert.append((task_id_str, error_type, timestamp))
        with self._get_write_conn(debt_changed=True) as conn:
            conn.execute("DELETE FROM tasks")
            conn.execute("DELETE FROM task_errors")
            if tasks_to_insert:
                conn.executemany(
                    "INSERT INTO tasks (task_id, payload, status, sequence, task_type) VALUES (?, ?, ?, ?, ?)",
                    tasks_to_insert
                )
            if errors_to_insert:
                conn.executemany(
                    "INSERT INTO task_errors (task_id, error_type, timestamp) VALUES (?, ?, ?)",
                    errors_to_insert
                )
        if dropped_duplicates:
            self._log(f"[TASK DEDUP] Удалено повторных назначений EPUB-глав: {dropped_duplicates}.")
        self._safe_request_ui_update()

