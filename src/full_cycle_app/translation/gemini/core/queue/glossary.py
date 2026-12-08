from __future__ import annotations

from .worker import TaskDBWorker

from .helpers import _decode_payload
from .helpers import _encode_payload
from .helpers import _glossary_task_phase
from .helpers import _task_type_from_payload
import hashlib
import json
from ...utils.glossary_discovery import normalize_source_key
import os
import sqlite3
import uuid


_MAX_CANONIZATION_EVIDENCE = 3


def _merge_candidate_evidence(occurrences: list[tuple[dict, bool]]) -> tuple[dict, bool]:
    # Сохраняет earliest candidate как основной и добавляет до двух разных контекстов,
    # предпочитая evidence из других глав. Это дает canonizer-у картину по книге,
    # не меняя саму двухфазную архитектуру и first-occurrence семантику.
    primary_candidate, _ = occurrences[0]
    merged = dict(primary_candidate)
    primary_key = (
        str(primary_candidate.get('chapter_path') or ''),
        str(primary_candidate.get('evidence') or ''),
    )
    seen_contexts = {primary_key}
    seen_chapters = {primary_key[0]} if primary_key[0] else set()
    additional = []

    def append_candidate(candidate: dict) -> bool:
        chapter_path = str(candidate.get('chapter_path') or '')
        evidence = str(candidate.get('evidence') or '')
        context_key = (chapter_path, evidence)
        if not evidence or context_key in seen_contexts:
            return False
        seen_contexts.add(context_key)
        if chapter_path:
            seen_chapters.add(chapter_path)
        additional.append({
            'type': str(candidate.get('type') or ''),
            'evidence': evidence,
            'chapter_path': chapter_path,
        })
        return True

    # Сначала берем другие главы: это дает более полезную вариативность контекста.
    for candidate, _ in occurrences[1:]:
        if len(additional) >= _MAX_CANONIZATION_EVIDENCE - 1:
            break
        chapter_path = str(candidate.get('chapter_path') or '')
        if chapter_path and chapter_path not in seen_chapters:
            append_candidate(candidate)

    # Если разных глав не хватило, добираем уникальные evidence из той же главы.
    for candidate, _ in occurrences[1:]:
        if len(additional) >= _MAX_CANONIZATION_EVIDENCE - 1:
            break
        append_candidate(candidate)

    if additional:
        merged['additional_evidence'] = additional
    return merged, any(is_partial for _, is_partial in occurrences)


class GlossaryOperations:
    def clear_glossary_results(self):
        with self._get_write_conn() as conn:
            conn.execute("DELETE FROM glossary_results")


    def save_glossary_discovery_batch(self, task_id: str, existing_candidates: list[dict], new_candidates: list[dict], partial: bool = False) -> dict:
        # Сохраняет validated discovery candidates текущего task для последующего глобального dedupe.
        prepared = []
        candidate_order = 0
        for candidates in (existing_candidates, new_candidates):
            for candidate in candidates:
                normalized = normalize_source_key(candidate.get('original'))
                if not normalized:
                    continue
                prepared.append((
                    str(task_id), candidate_order, normalized, int(bool(partial)),
                    json.dumps(candidate, ensure_ascii=False, separators=(',', ':')),
                ))
                candidate_order += 1
        with self._get_write_conn() as conn:
            conn.execute("DELETE FROM glossary_discovery_results WHERE task_id = ?", (str(task_id),))
            if prepared:
                conn.executemany(
                    """INSERT OR REPLACE INTO glossary_discovery_results
                       (task_id, candidate_order, normalized_original, partial, candidate_json)
                       VALUES (?, ?, ?, ?, ?)""",
                    prepared
                )
        return {
            'existing': len(existing_candidates),
            'new': len(new_candidates),
            'total': len(prepared),
            'partial': bool(partial),
        }


    def _enqueue_glossary_canonization_if_ready_in_conn(self, conn, batch_size: int) -> dict:
        # Создает canonization batches только после терминального завершения всех parallel discovery tasks.
        active_rows = conn.execute(
            "SELECT payload FROM tasks WHERE task_type = 'glossary_batch_task' AND status IN ('pending', 'in_progress', 'held')"
        ).fetchall()
        if any(_glossary_task_phase(_decode_payload(row['payload'])) == 'discovery' for row in active_rows):
            return {'ready': False, 'tasks': 0, 'occurrences': 0, 'unique': 0, 'duplicates': 0}
        all_rows = conn.execute("SELECT payload FROM tasks WHERE task_type = 'glossary_batch_task'").fetchall()
        if any(_glossary_task_phase(_decode_payload(row['payload'])) == 'canonization' for row in all_rows):
            return {'ready': False, 'tasks': 0, 'occurrences': 0, 'unique': 0, 'duplicates': 0}
        rows = conn.execute(
            """SELECT d.normalized_original, d.partial, d.candidate_json, t.sequence
               FROM glossary_discovery_results AS d
               JOIN tasks AS t ON t.task_id = d.task_id
               ORDER BY t.sequence ASC, d.candidate_order ASC, d.id ASC"""
        ).fetchall()
        grouped_candidates = {}
        normalized_order = []
        for row in rows:
            normalized = row['normalized_original']
            candidate = json.loads(row['candidate_json'])
            if normalized not in grouped_candidates:
                grouped_candidates[normalized] = []
                normalized_order.append(normalized)
            grouped_candidates[normalized].append((candidate, bool(row['partial'])))
        unique_candidates = [
            _merge_candidate_evidence(grouped_candidates[normalized])
            for normalized in normalized_order
        ]
        batch_size = max(1, min(int(batch_size or 50), 500))
        max_seq_row = conn.execute("SELECT MAX(sequence) FROM tasks").fetchone()
        next_sequence = (max_seq_row[0] if max_seq_row and max_seq_row[0] is not None else -1) + 1
        tasks_to_insert = []
        for offset in range(0, len(unique_candidates), batch_size):
            batch = unique_candidates[offset:offset + batch_size]
            candidates = [candidate for candidate, _ in batch]
            chapters = []
            for candidate in candidates:
                chapter_paths = [candidate.get('chapter_path', '')]
                chapter_paths.extend(
                    item.get('chapter_path', '')
                    for item in candidate.get('additional_evidence', [])
                    if isinstance(item, dict)
                )
                for chapter_path in chapter_paths:
                    if chapter_path and chapter_path not in chapters:
                        chapters.append(chapter_path)
            metadata = {
                'phase': 'canonization',
                'candidates': candidates,
                'discovery_partial': any(is_partial for _, is_partial in batch),
            }
            task_id = str(uuid.uuid4())
            payload = ('glossary_batch_task', '', tuple(chapters), metadata)
            tasks_to_insert.append((
                task_id, _encode_payload(payload), 'pending', next_sequence + len(tasks_to_insert),
                _task_type_from_payload(payload),
            ))
        if tasks_to_insert:
            conn.executemany(
                "INSERT INTO tasks (task_id, payload, status, sequence, task_type) VALUES (?, ?, ?, ?, ?)",
                tasks_to_insert
            )
        return {
            'ready': True,
            'tasks': len(tasks_to_insert),
            'occurrences': len(rows),
            'unique': len(unique_candidates),
            'duplicates': len(rows) - len(unique_candidates),
            'multi_evidence_terms': sum(1 for candidate, _ in unique_candidates if candidate.get('additional_evidence')),
            'evidence_contexts': sum(
                1 + len(candidate.get('additional_evidence', []))
                for candidate, _ in unique_candidates
            ),
        }


    def _announce_glossary_phase_transition(self, stats: dict):
        # Публикует диагностичный итог global dedupe и будит engine при появлении canonization tasks.
        if not stats or not stats.get('ready'):
            return
        self._log(
            f"[GLOSSARY GLOBAL] Discovery завершен: occurrences={stats['occurrences']}, "
            f"unique={stats['unique']}, duplicates_removed={stats['duplicates']}, "
            f"multi_evidence_terms={stats.get('multi_evidence_terms', 0)}, "
            f"evidence_contexts={stats.get('evidence_contexts', stats['unique'])}, "
            f"canonization_batches={stats['tasks']}."
        )
        if stats.get('tasks', 0) > 0:
            self._post_event('tasks_added', {'count': stats['tasks'], 'source': 'glossary_global_dedupe'})
        self._safe_request_ui_update()


    def save_glossary_batch(self, task_id: str, timestamp: float, chapters_json: str, glossary_list: list) -> dict:
        # Считает existing terms и сохраняет glossary batch одной writer-транзакцией без второго DB round-trip.
        """
        Сохраняет пакет терминов.
        Статистика new/updated считается до INSERT внутри той же сериализованной транзакции.
        Точный retry того же task_id не размножает идентичные glossary rows.
        """
        if not glossary_list:
            return {'new': 0, 'updated': 0, 'total': 0}
        prepared_rows = [
            (item['original'].strip().lower(), str(task_id), timestamp, chapters_json, item['original'], item['rus'], item['note'])
            for item in glossary_list
        ]
        batch_originals = sorted({row[0] for row in prepared_rows if row[0]})
        existing_keys = set()
        same_task_signatures = set()
        with self._get_write_conn() as conn:
            chunk_size = 900
            for i in range(0, len(batch_originals), chunk_size):
                chunk = batch_originals[i:i + chunk_size]
                placeholders = ','.join('?' for _ in chunk)
                rows = conn.execute(
                    f"SELECT task_id, LOWER(TRIM(original)) AS original_key, rus, note FROM glossary_results WHERE LOWER(TRIM(original)) IN ({placeholders})",
                    chunk
                ).fetchall()
                for row in rows:
                    existing_keys.add(row['original_key'])
                    if row['task_id'] == str(task_id):
                        same_task_signatures.add((row['original_key'], row['rus'], row['note']))
            data_to_insert = [
                row[1:] for row in prepared_rows
                if (row[0], row[5], row[6]) not in same_task_signatures
            ]
            if data_to_insert:
                conn.executemany(
                    """INSERT INTO glossary_results
                       (task_id, timestamp, chapters_json, original, rus, note)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    data_to_insert
                )
        updated_count = len(existing_keys.intersection(batch_originals))
        new_count = max(0, len(batch_originals) - updated_count)
        return {'new': new_count, 'updated': updated_count, 'total': len(glossary_list)}


    def fetch_and_clean_glossary(self, mode: str = 'supplement', cleanup_threshold: float = 0.3, min_count: int = 500, return_raw: bool = False) -> list:
        # Читает glossary history с дедупликацией и скрывает только ожидаемые SQLite failures.
        """
        Центральный метод доступа к глоссарию.
        Логика:
        1. Если mode='accumulate' И return_raw=True -> Возвращает ВСЮ историю (для просмотра в UI).
        2. Во всех остальных случаях -> Возвращает дедуплицированный 'чистый' список (для AI или чистого UI).
        3. Если mode != 'accumulate' -> Может запустить фоновую очистку базы от мусора.
        """
        clean_data = []
        should_cleanup = False
        stats = (0, 0)
        # --- СЦЕНАРИЙ 1: "ДАЙ МНЕ ВСЁ" (Только для режима Накопления) ---
        # Если мы в режиме обновления/дополнения, raw-дамп не имеет смысла, 
        # поэтому мы проваливаемся в Сценарий 2, чтобы показать результат логики слияния.
        if return_raw and mode == 'accumulate':
            sql_query = "SELECT original, rus, note, timestamp FROM glossary_results ORDER BY timestamp ASC"
            try:
                with self._get_read_only_conn() as conn:
                    cursor = conn.execute(sql_query)
                    # Возвращаем "как есть", база выступает просто архивом
                    return [dict(row) for row in cursor.fetchall()]
            except sqlite3.Error as e:
                self._log(f"[TaskManager] Ошибка raw-чтения глоссария: {e}")
                return []
        # --- СЦЕНАРИЙ 2: "УМНАЯ ДЕДУПЛИКАЦИЯ" (Для AI или режимов Update/Supplement) ---
        if mode == 'supplement':
            order_direction = 'ASC'  # Старые важнее (First write wins)
        else:
            order_direction = 'DESC' # Новые важнее (Last write wins) или accumulate для AI
        # SQL с дедупликацией "на лету" через оконные функции
        sql_query = f"""
        WITH RankedTerms AS (
            SELECT 
                id, original, rus, note, timestamp,
                ROW_NUMBER() OVER (
                    PARTITION BY LOWER(TRIM(original)) 
                    ORDER BY timestamp {order_direction}, id {order_direction}
                ) as rn
            FROM glossary_results
        )
        SELECT original, rus, note, timestamp FROM RankedTerms WHERE rn = 1 ORDER BY timestamp ASC;
        """
        try:
            with self._get_read_only_conn() as conn:
                cursor = conn.execute(sql_query)
                clean_data = [dict(row) for row in cursor.fetchall()]
                # Логика проверки на мусор нужна ТОЛЬКО если мы НЕ в режиме накопления
                if mode != 'accumulate':
                    unique_count = len(clean_data)
                    if unique_count > min_count:
                        total_cursor = conn.execute("SELECT COUNT(*) FROM glossary_results")
                        total_count = total_cursor.fetchone()[0]
                        trash_count = total_count - unique_count
                        if trash_count > 0 and (trash_count / unique_count) > cleanup_threshold:
                            should_cleanup = True
                            stats = (total_count, unique_count)
        except sqlite3.Error as e:
            self._log(f"[TaskManager] Ошибка smart-чтения глоссария: {e}")
            return []
        # Запуск фоновой очистки (строго запрещена для accumulate)
        if should_cleanup:
            if self._glossary_cleanup_worker is None or not self._glossary_cleanup_worker.isRunning():
                self._log(f"[DB MONITOR] 🚨 Мусора > {cleanup_threshold:.0%}. Запуск фоновой очистки.")
                self._glossary_cleanup_worker = TaskDBWorker(
                    self._surgical_cleanup,
                    order_direction=order_direction,
                    stats=stats
                )
                self._glossary_cleanup_worker.start()
        return clean_data


    def _surgical_cleanup(self, order_direction: str, stats: tuple):
        # Удаляет проигравшие glossary duplicates и не маскирует programming errors.
        """
        Исполнительный метод для воркера. 
        Выполняет ТОЛЬКО удаление через защищенное соединение на запись.
        """
        total_before, unique_should_be = stats
        # Запрос на удаление проигравших
        delete_query = f"""
        DELETE FROM glossary_results 
        WHERE id NOT IN (
            SELECT id FROM (
                SELECT id, 
                       ROW_NUMBER() OVER (
                           PARTITION BY LOWER(TRIM(original)) 
                           ORDER BY timestamp {order_direction}, id {order_direction}
                       ) as rn
                FROM glossary_results
            ) WHERE rn = 1
        )
        """
        # _get_write_conn встанет в очередь PatientLock и выполнит транзакцию
        try:
            with self._get_write_conn() as conn:
                conn.execute(delete_query)
            self._log(f"[DB CLEANER] 🧹 Очистка завершена. Удалено ~{total_before - unique_should_be} дубликатов.")
        except sqlite3.Error as e:
            self._log(f"[DB CLEANER ERROR] Ошибка при очистке: {e}")


    def _get_epub_signature(self, filepath: str) -> str:
        # Строит bounded EPUB signature и возвращает READ_ERROR только для ожидаемого file I/O.
        """
        Создает уникальный цифровой отпечаток файла (размер + хеш начала и конца).
        """
        if not os.path.exists(filepath):
            return "FILE_NOT_FOUND"
        stat = os.stat(filepath)
        size = stat.st_size
        # MD5 достаточно для проверки целостности/идентичности файла в этом контексте
        h = hashlib.md5()
        h.update(str(size).encode('utf-8'))
        try:
            with open(filepath, 'rb') as f:
                # Хешируем первые 8кб
                h.update(f.read(8192))
                # И последние 8кб (если файл достаточно большой)
                if size > 16384:
                    f.seek(-8192, 2)
                    h.update(f.read(8192))
        except OSError:
            return "READ_ERROR"
        return h.hexdigest()

