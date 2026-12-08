from __future__ import annotations

from .helpers import _decode_payload
import contextlib
import json
import os
import sqlite3
import threading
import time
import uuid


class SnapshotsOperations:
    def configure_recovery_checkpoint(self, snapshot_path: str | None, current_epub_path: str | None):
        # Переключает recovery target только после terminal flush старого dirty snapshot.
        previous = (self._recovery_snapshot_path, self._recovery_epub_path)
        requested = (snapshot_path, current_epub_path)
        if previous[0] and previous[1] and previous != requested:
            self.flush_recovery_checkpoint(announce=False)
        with self._checkpoint_state_lock:
            self._recovery_snapshot_path = snapshot_path
            self._recovery_epub_path = current_epub_path
            if snapshot_path and current_epub_path:
                return
            timer = self._checkpoint_timer
            self._checkpoint_timer = None
            self._checkpoint_dirty = False
        if timer is not None:
            timer.cancel()


    def _schedule_recovery_checkpoint(self):
        # Объединяет частые commits в один background SQLite backup.
        if not self._recovery_snapshot_path or not self._recovery_epub_path:
            return
        with self._checkpoint_state_lock:
            self._checkpoint_dirty = True
            if self._checkpoint_timer is not None and self._checkpoint_timer.is_alive():
                return
            timer = threading.Timer(self._checkpoint_interval_seconds, self._flush_recovery_checkpoint_background)
            timer.daemon = True
            self._checkpoint_timer = timer
            timer.start()


    def flush_recovery_checkpoint(self, *, announce: bool = False) -> bool:
        # Синхронно доводит последний dirty state до disk только для explicit durability/inspection barrier.
        with self._checkpoint_state_lock:
            timer = self._checkpoint_timer
            self._checkpoint_timer = None
            dirty = bool(self._checkpoint_dirty)
            self._checkpoint_dirty = False
            snapshot_path = self._recovery_snapshot_path
            epub_path = self._recovery_epub_path
        if timer is not None:
            timer.cancel()
        if not dirty or not snapshot_path or not epub_path:
            return False
        with self._get_read_only_conn() as source_conn:
            success = self._write_queue_snapshot_from_connection(
                source_conn, snapshot_path, epub_path, announce=announce,
            )
        if not success:
            with self._checkpoint_state_lock:
                if self._recovery_snapshot_path == snapshot_path and self._recovery_epub_path == epub_path:
                    self._checkpoint_dirty = True
            self._schedule_recovery_checkpoint()
        return success


    def _flush_recovery_checkpoint_background(self):
        # Сохраняет последний queue snapshot вне GUI/writer hot path и повторяется только при новых commits.
        with self._checkpoint_state_lock:
            self._checkpoint_timer = None
            if not self._checkpoint_dirty:
                return
            self._checkpoint_dirty = False
            snapshot_path = self._recovery_snapshot_path
            epub_path = self._recovery_epub_path
        success = True
        if snapshot_path and epub_path:
            try:
                with self._get_read_only_conn() as source_conn:
                    success = self._write_queue_snapshot_from_connection(
                        source_conn, snapshot_path, epub_path, announce=False,
                    )
            except Exception as exc:
                success = False
                print(f'[DB RECOVERY ERROR] Background checkpoint failed: {exc}')
        if not success:
            with self._checkpoint_state_lock:
                if self._recovery_snapshot_path == snapshot_path and self._recovery_epub_path == epub_path:
                    self._checkpoint_dirty = True
        with self._checkpoint_state_lock:
            needs_follow_up = bool(
                self._checkpoint_dirty and self._recovery_snapshot_path and self._recovery_epub_path
            )
        if needs_follow_up:
            self._schedule_recovery_checkpoint()


    def _validate_snapshot_connection(self, disk_conn: sqlite3.Connection, current_epub_path: str) -> None:
        # Проверяет базовую recovery-схему, целостность и EPUB identity до additive upgrade в staging.
        try:
            integrity_row = disk_conn.execute("PRAGMA quick_check").fetchone()
            if not integrity_row or integrity_row[0] != 'ok':
                raise ValueError("Файл базы данных поврежден.")
            table_rows = disk_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            available_tables = {row['name'] if isinstance(row, sqlite3.Row) else row[0] for row in table_rows}
            required_tables = {'tasks', 'task_errors', 'chunk_results', 'glossary_results', 'meta_info'}
            missing_tables = sorted(required_tables - available_tables)
            if missing_tables:
                raise ValueError(f"Файл устарел или поврежден (нет таблиц: {', '.join(missing_tables)}).")
            cursor = disk_conn.execute("SELECT value FROM meta_info WHERE key='epub_sig'")
            row = cursor.fetchone()
            saved_sig = row['value'] if isinstance(row, sqlite3.Row) else (row[0] if row else None)
            if saved_sig != self._get_epub_signature(current_epub_path):
                raise ValueError("Файл очереди не соответствует выбранной книге (хеш не совпал).")
        except sqlite3.DatabaseError as e:
            raise ValueError("Файл базы данных поврежден.") from e


    def inspect_queue_snapshot(self, snapshot_path: str, current_epub_path: str) -> dict | None:
        # Доводит configured dirty snapshot до durability barrier и затем читает согласованный disk state.
        configured_path = self._recovery_snapshot_path
        if configured_path and os.path.normcase(os.path.abspath(configured_path)) == os.path.normcase(os.path.abspath(snapshot_path)):
            self.flush_recovery_checkpoint(announce=False)
        with self._checkpoint_write_lock:
            if not os.path.exists(snapshot_path):
                return None
            try:
                with contextlib.closing(sqlite3.connect(snapshot_path)) as disk_conn:
                    disk_conn.row_factory = sqlite3.Row
                    self._validate_snapshot_connection(disk_conn, current_epub_path)
                    rows = disk_conn.execute("SELECT status, COUNT(*) AS count FROM tasks GROUP BY status").fetchall()
                    counts = {row['status']: row['count'] for row in rows}
            except sqlite3.DatabaseError as e:
                raise ValueError("Файл базы данных поврежден.") from e
        recoverable_count = sum(counts.get(status, 0) for status in ('pending', 'in_progress', 'held'))
        return {
            'recoverable_count': recoverable_count,
            'pending': counts.get('pending', 0),
            'in_progress': counts.get('in_progress', 0),
            'held': counts.get('held', 0),
            'completed': counts.get('completed', 0),
            'failed': counts.get('failed', 0),
        }


    def _write_queue_snapshot_from_connection(self, source_conn: sqlite3.Connection, snapshot_path: str, current_epub_path: str, *, announce: bool) -> bool:
        # Сериализует concurrent manual/background backups и атомарно заменяет только полный SQLite snapshot.
        with self._checkpoint_write_lock:
            return self._write_queue_snapshot_unlocked(source_conn, snapshot_path, current_epub_path, announce=announce)


    def _write_queue_snapshot_unlocked(self, source_conn: sqlite3.Connection, snapshot_path: str, current_epub_path: str, *, announce: bool) -> bool:
        # Пишет old-or-new SQLite snapshot из уже согласованного source connection.
        signature = self._get_epub_signature(current_epub_path)
        temp_path = f"{snapshot_path}.{uuid.uuid4().hex}.tmp"
        disk_conn = None
        try:
            snapshot_dir = os.path.dirname(snapshot_path)
            if snapshot_dir:
                os.makedirs(snapshot_dir, exist_ok=True)
            disk_conn = sqlite3.connect(temp_path)
            source_conn.backup(disk_conn)
            disk_conn.execute("CREATE TABLE IF NOT EXISTS meta_info (key TEXT PRIMARY KEY, value TEXT)")
            disk_conn.execute("INSERT OR REPLACE INTO meta_info VALUES ('epub_sig', ?)", (signature,))
            disk_conn.execute("INSERT OR REPLACE INTO meta_info VALUES ('epub_path', ?)", (current_epub_path,))
            disk_conn.commit()
            disk_conn.close()
            disk_conn = None
            os.replace(temp_path, snapshot_path)
            if announce:
                self._log(f"[DB] 💾 Очередь задач сохранена в '{os.path.basename(snapshot_path)}'.")
            return True
        except (OSError, sqlite3.Error) as e:
            if announce:
                self._log(f"[DB ERROR] Не удалось сохранить recovery checkpoint: {e}")
            else:
                print(f"[DB RECOVERY ERROR] Не удалось сохранить checkpoint: {e}")
            return False
        finally:
            if disk_conn:
                disk_conn.close()
            if os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except OSError:
                    pass


    def save_queue_snapshot(self, snapshot_path: str, current_epub_path: str) -> bool:
        # Создает атомарный ручной snapshot из согласованного read connection.
        with self._get_read_only_conn() as source_conn:
            return self._write_queue_snapshot_from_connection(
                source_conn,
                snapshot_path,
                current_epub_path,
                announce=True
            )


    def load_queue_snapshot(self, snapshot_path: str, current_epub_path: str) -> list | None:
        # Валидирует snapshot, обновляет staging до текущей additive schema и только затем заменяет live DB.
        if not os.path.exists(snapshot_path):
            return None
        disk_conn = None
        staging_conn = None
        mem_conn = None
        try:
            disk_conn = sqlite3.connect(snapshot_path)
            disk_conn.row_factory = sqlite3.Row
            self._validate_snapshot_connection(disk_conn, current_epub_path)
            staging_conn = sqlite3.connect(':memory:')
            staging_conn.row_factory = sqlite3.Row
            staging_conn.execute("PRAGMA foreign_keys = ON;")
            disk_conn.backup(staging_conn)
            self._create_schema(staging_conn)
            integrity_row = staging_conn.execute("PRAGMA quick_check").fetchone()
            if not integrity_row or integrity_row[0] != 'ok':
                raise ValueError("Файл базы данных поврежден.")
            staging_conn.execute(
                "UPDATE tasks SET status = 'pending', worker_id = NULL, priority = CASE WHEN priority < 1 THEN 1 ELSE priority END WHERE status = 'in_progress'"
            )
            staging_conn.execute(
                "UPDATE translation_debts SET status = 'pending', worker_id = NULL, updated_at = ? WHERE status = 'in_progress'",
                (time.time(),),
            )
            staging_conn.commit()
            extracted_chapters = []
            seen_chapters = set()
            cursor = staging_conn.execute("SELECT payload FROM tasks ORDER BY priority DESC, sequence ASC")
            for row in cursor.fetchall():
                try:
                    payload = _decode_payload(row['payload'])
                    task_type = payload[0]
                    chapters_in_task = []
                    if task_type in ('epub', 'epub_chunk'):
                        chapters_in_task = [payload[2]]
                    elif task_type in ('epub_batch', 'glossary_batch_task', 'chapter_context_task'):
                        chapters_in_task = payload[2]
                    for chapter in chapters_in_task:
                        if chapter not in seen_chapters:
                            extracted_chapters.append(chapter)
                            seen_chapters.add(chapter)
                except (json.JSONDecodeError, IndexError, TypeError):
                    continue
            self._chancellor_lock.acquire()
            try:
                mem_conn = self._get_conn()
                staging_conn.backup(mem_conn)
            finally:
                if mem_conn:
                    mem_conn.close()
                    mem_conn = None
                self._chancellor_lock.release()
            self._invalidate_translation_debt_cache()
            self._notify_work_change()
            self._safe_request_ui_update()
            self._log("[DB] 📂 Очередь задач успешно восстановлена из recovery checkpoint.")
            return extracted_chapters
        except Exception as e:
            self._log(f"[DB LOAD ERROR] {e}")
            raise
        finally:
            if staging_conn:
                staging_conn.close()
            if disk_conn:
                disk_conn.close()

