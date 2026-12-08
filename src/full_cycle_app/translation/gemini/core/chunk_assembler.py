import os
import threading
import zipfile
import re
import json
import time
from collections import defaultdict, Counter
from PyQt6 import QtWidgets
from PyQt6 import QtCore
from PyQt6.QtCore import QObject, pyqtSignal, pyqtSlot
from ..api import config as api_config
from ..utils.text import prettify_html, process_body_tag
from ..utils.atomic_io import atomic_write_text
from .worker_helpers.translation_completeness import finalize_publication_html
class ChunkAssembler(QObject):
    """
    Отслеживает и собирает переведенные чанки в финальные файлы глав.
    Класс является потокобезопасным.
    """
    def __init__(self, output_folder, project_manager=None, settings=None):
        # Инициализирует assembler и сохраняет явный default-settings contract.
        super().__init__()
        self.bus = QtWidgets.QApplication.instance().event_bus
        self.bus.event_posted.connect(self.on_event)
        self.settings = settings
        self.output_folder = output_folder
        self.project_manager = project_manager
        # self.assembly_bay и self.lock больше не нужны
        self.session_id = None
    @pyqtSlot(dict)
    def on_event(self, event: dict):
        """Принимает события из общей шины."""
        event_name = event.get('event')
        if event_name in ['task_state_changed', 'session_started']:
            if self.session_id is None and event.get('session_id'):
                self.session_id = event.get('session_id')
            # Запускаем проверку асинхронно, чтобы не блокировать поток событий
            QtCore.QTimer.singleShot(0, self.run_final_assembly_check)
    def _post_event(self, name: str, data: dict = None):
        event = {
            'event': name, 'source': 'ChunkAssembler', 
            'session_id': self.session_id, 'data': data or {}
        }
        self.bus.event_posted.emit(event)
    def _assemble_chapter_from_db(self, task_ids: list, original_chapter_path: str):
        # Материализует главу идемпотентно и уничтожает chunk evidence только после успешной записи и project-map commit.
        """
        Собирает полный комплект completed chunks без раннего destructive consume.
        При сбое файла, project map или процесса chunk_results остаются пригодны для повторной сборки после recovery.
        """
        app = QtWidgets.QApplication.instance()
        if not hasattr(app, 'task_manager'):
            return False
        try:
            placeholders = ','.join('?' for _ in task_ids)
            with app.task_manager._get_read_only_conn() as conn:
                conn.execute("BEGIN")
                results = conn.execute(
                    f"SELECT task_id, translated_content, provider_id FROM chunk_results WHERE task_id IN ({placeholders})",
                    task_ids
                ).fetchall()
                if len(results) != len(task_ids):
                    print(f"[ASSEMBLER_RACE_CONDITION] Сборка для '{os.path.basename(original_chapter_path)}' отменена: комплект результатов уже неполон.")
                    return False
                chunk_infos_rows = conn.execute(
                    f"SELECT task_id, payload FROM tasks WHERE task_id IN ({placeholders}) AND status = 'completed'",
                    task_ids
                ).fetchall()
                if len(chunk_infos_rows) != len(task_ids):
                    print(f"[ASSEMBLER_RACE_CONDITION] Сборка для '{os.path.basename(original_chapter_path)}' отменена: комплект completed-задач уже изменен.")
                    return False
            results_map = {row['task_id']: row['translated_content'] for row in results}
            chunk_infos = [{'task_id': row['task_id'], 'payload': json.loads(row['payload'])} for row in chunk_infos_rows]
            first_payload = chunk_infos[0]['payload']
            epub_path, total_chunks, prefix, suffix = first_payload[1], first_payload[5], first_payload[6], first_payload[7]
            self._post_event('log_message', {'message': f"[ASSEMBLER] Комплект из {total_chunks} чанков для '{os.path.basename(original_chapter_path)}' готов к crash-safe сборке…"})
            self._post_event('assembly_state_changed', {'original_chapter_path': original_chapter_path, 'state': 'assembling', 'chunk_count': total_chunks})
            provider_id = Counter(row['provider_id'] for row in results).most_common(1)[0][0] if results else 'gemini'
            sorted_chunk_infos = sorted(chunk_infos, key=lambda x: x['payload'][4])
            sorted_chunks = [process_body_tag(results_map[info['task_id']], return_parts=False, body_content_only=True) for info in sorted_chunk_infos]
            full_content = "".join(sorted_chunks)
            original_content = prefix + "".join(info['payload'][3] for info in sorted_chunk_infos) + suffix
            final_html = prefix + full_content + suffix
            if self.settings:
                if self.settings.get("use_prettify", False):
                    final_html = prettify_html(final_html)
            else:
                final_html = prettify_html(final_html)
            final_html = finalize_publication_html(original_content, final_html, current_chapter_path=original_chapter_path)
            provider_config = api_config.api_providers().get(provider_id, {})
            file_suffix = provider_config.get('file_suffix', '_translated.html')
            new_filename = f"{os.path.splitext(os.path.basename(original_chapter_path))[0]}{file_suffix}"
            destination_dir = os.path.join(self.output_folder, os.path.dirname(original_chapter_path))
            os.makedirs(destination_dir, exist_ok=True)
            final_path = os.path.join(destination_dir, new_filename)
            atomic_write_text(final_path, final_html)
            if self.project_manager:
                quality_store = getattr(self.project_manager, 'quality_store', None)
                if quality_store:
                    quality_store.record_translation_with_provenance(
                        original_path=original_chapter_path,
                        source_content=original_content,
                        translated_content=final_html,
                        version_suffix=file_suffix,
                        provider_id=provider_id,
                        quality_status='deterministic_accepted',
                    )
                relative_path = os.path.relpath(final_path, self.output_folder)
                self.project_manager.register_translation(original_chapter_path, file_suffix, relative_path)
            finalized = app.task_manager.replace_chunks_with_chapter(
                chunk_task_ids=task_ids, epub_path=epub_path, original_chapter_path=original_chapter_path
            )
            if not finalized:
                self._post_event('log_message', {'message': f"[ASSEMBLER] Финализация '{os.path.basename(original_chapter_path)}' пропущена: chunk state уже изменен другим исполнителем."})
                return False
            self._post_event('log_message', {'message': f"[ASSEMBLER] ✅ Глава '{os.path.basename(original_chapter_path)}' успешно собрана из комплекта."})
            self._post_event('assembly_finished', {'original_chapter_path': original_chapter_path, 'chunk_count': total_chunks})
            return True
        except Exception as e:
            self._post_event('log_message', {'message': f"[ASSEMBLER_ERROR] КРИТИЧЕСКАЯ ОШИБКА при сборке главы '{os.path.basename(original_chapter_path)}': {e}"})
            self._post_event('assembly_state_changed', {'original_chapter_path': original_chapter_path, 'state': 'retryable_local_error', 'error': f'{type(e).__name__}: {e}'})
            return False
    def _ready_assembly_sets(self) -> list[tuple[list[str], str]]:
        # Возвращает стабильный список полных chunk-комплектов, готовых к синхронной crash-safe сборке.
        if not self.project_manager:
            return []
        app = QtWidgets.QApplication.instance()
        if not hasattr(app, 'task_manager'):
            return []
        with app.task_manager._get_read_only_conn() as conn:
            cursor = conn.execute("SELECT task_id, payload FROM tasks WHERE status = 'completed' AND payload LIKE '%\"epub_chunk\"%'")
            completed_chunks = cursor.fetchall()
        if not completed_chunks:
            return []
        chunks_by_chapter_and_index = defaultdict(lambda: defaultdict(list))
        for row in completed_chunks:
            try:
                payload = json.loads(row['payload'])
                if payload[0] == 'epub_chunk' and len(payload) >= 6:
                    chunks_by_chapter_and_index[payload[2]][payload[4]].append({'task_id': row['task_id'], 'payload': payload})
            except (json.JSONDecodeError, IndexError, TypeError):
                continue
        ready = []
        for chapter_path, grouped_chunks in chunks_by_chapter_and_index.items():
            first_index_group = next(iter(grouped_chunks.values()), [])
            if not first_index_group:
                continue
            total_chunks_needed = first_index_group[0]['payload'][5]
            if not all(index in grouped_chunks for index in range(total_chunks_needed)):
                continue
            num_possible_assemblies = min(len(grouped_chunks[index]) for index in range(total_chunks_needed))
            for assembly_index in range(num_possible_assemblies):
                infos = [grouped_chunks[index][assembly_index] for index in range(total_chunks_needed)]
                ready.append(([info['task_id'] for info in infos], chapter_path))
        return ready
    def pending_assembly_count(self) -> int:
        # Возвращает число полных chunk-комплектов, которые уже не требуют Gemini и ждут только локальную сборку.
        return len(self._ready_assembly_sets())

    def finalize_ready_assemblies(self, max_attempts: int = 3) -> int:
        # Локально повторяет только assembly готовых chunks; ни один успешный provider chunk повторно не переводится.
        assembled = 0
        max_attempts = max(1, int(max_attempts or 1))
        for task_ids, chapter_path in self._ready_assembly_sets():
            for attempt in range(1, max_attempts + 1):
                if self._assemble_chapter_from_db(task_ids, chapter_path):
                    assembled += 1
                    break
                if attempt < max_attempts:
                    delay = min(0.75, 0.15 * (2 ** (attempt - 1)))
                    self._post_event('log_message', {
                        'message': f"[ASSEMBLER-RETRY] '{os.path.basename(chapter_path)}': локальная сборка {attempt}/{max_attempts} не завершена; повтор через {delay:.2f}с без Gemini-запроса."
                    })
                    self._post_event('assembly_state_changed', {
                        'original_chapter_path': chapter_path,
                        'state': 'retrying',
                        'attempt': attempt,
                        'max_attempts': max_attempts,
                        'delay_seconds': delay,
                    })
                    time.sleep(delay)
            else:
                self._post_event('assembly_state_changed', {
                    'original_chapter_path': chapter_path,
                    'state': 'failed_local',
                    'attempt': max_attempts,
                    'max_attempts': max_attempts,
                })
        return assembled
    def run_final_assembly_check(self):
        # Планирует обычную UI-safe сборку каждого готового комплекта, не являясь terminal barrier.
        for task_ids, chapter_path in self._ready_assembly_sets():
            QtCore.QTimer.singleShot(0, lambda ids=task_ids, path=chapter_path: self._assemble_chapter_from_db(ids, path))
