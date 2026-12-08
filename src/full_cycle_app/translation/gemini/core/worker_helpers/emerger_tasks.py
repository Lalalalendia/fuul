import zipfile
from collections import Counter
from full_cycle_app.translation.gemini.utils.text import brute_force_split
class EmergencyTask:
    def __init__(self, worker):
        # Сохраняет worker context для emergency queue mutations.
        self.worker = worker
    def _handle_chunk_split(self, task_info, task_history):
        # Делит исходную EPUB-главу и не маскирует programming/DB ошибки как обычный CHUNK_ERROR.
        """
        Логика разделения большой задачи на чанки при критической ошибке (например, Context Overflow).
        """
        try:
            _, epub_path, chapter_path, *_ = task_info[1]
            with open(epub_path, 'rb') as f:
                with zipfile.ZipFile(f, "r") as zf:
                    content = zf.read(chapter_path).decode("utf-8", "ignore")
        except (OSError, zipfile.BadZipFile, KeyError, ValueError) as split_exc:
            self.worker._post_event('log_message', {'message': f"[ERROR] Не удалось прочитать задачу для разделения: {split_exc}"})
            return (task_info, False, 'CHUNK_ERROR', f"Ошибка разделения: {split_exc}")
        prefix, chunks, suffix = brute_force_split(content)
        chunks = [chunk for chunk in chunks if chunk and chunk.strip()]
        if len(chunks) < 2:
            message = "Emergency split не создал две непустые части."
            self.worker._post_event('log_message', {'message': f"[ERROR] {message}"})
            return (task_info, False, 'CHUNK_ERROR', message)
        new_tasks = []
        for i, chunk_content in enumerate(chunks):
            task_data = ('epub_chunk', epub_path, chapter_path, chunk_content, i, len(chunks), prefix, suffix)
            new_tasks.append(task_data)
        smart_history_to_pass = None
        parent_errors = task_history.get('errors', {})
        if parent_errors:
            most_common_error = Counter(parent_errors).most_common(1)[0][0]
            smart_history_to_pass = {'errors': {most_common_error: 1}}
        self.worker.task_manager.add_priority_tasks(new_tasks, parent_history=smart_history_to_pass)
        self.worker._post_event('tasks_added', {'count': len(new_tasks)})
        return (task_info, False, 'SPLIT_FOR_RETRY', f"Разделено на {len(chunks)} частей")
