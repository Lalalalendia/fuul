# full_cycle_app.translation.gemini/utils/project_manager.py
import os
import json
import hashlib
import time
# --- ИЗМЕНЕНИЕ 1: Импортируем threading целиком ---
import threading
from full_cycle_app.translation.gemini.locking import PatientLock
import zipfile
import re
from ..api import config as api_config
from .atomic_io import atomic_write_json
from .translation_quality_store import TranslationQualityStore
_PROJECT_LOCKS_GUARD = threading.Lock()
_PROJECT_LOCKS = {}
def _get_project_lock(project_folder: str):
    # Возвращает общий lock для всех manager-экземпляров, работающих с одной project-папкой.
    lock_key = os.path.normcase(os.path.abspath(project_folder))
    with _PROJECT_LOCKS_GUARD:
        lock = _PROJECT_LOCKS.get(lock_key)
        if lock is None:
            lock = PatientLock()
            _PROJECT_LOCKS[lock_key] = lock
        return lock
class TranslationProjectManager:
    """
    Управляет индексным файлом 'translation_map.json' для проекта.
    Версия 8.2: Использует RLock для предотвращения deadlock'ов.
    """
    def __init__(self, project_folder):
        # Инициализирует project paths, quality store и общий lock для одной project-папки.
        self.project_folder = project_folder
        self.map_file_path = os.path.join(project_folder, 'translation_map.json')
        self.glossary_map_path = os.path.join(project_folder, 'glossary_generation_map.json')
        self.project_glossary_path = os.path.join(project_folder, 'project_glossary.json')
        self.project_non_terms_path = os.path.join(project_folder, 'project_non_terms.json')
        self.chapter_context_dir = os.path.join(project_folder, 'chapter_context')
        self.chapter_context_conflicts_path = os.path.join(project_folder, 'chapter_context_conflicts.json')
        self.semantic_session_ledger_path = os.path.join(project_folder, 'semantic_session_ledger.json')
        self.quality_store = TranslationQualityStore(project_folder)
        self.lock = _get_project_lock(project_folder)
        self.data = self._load()
    def _load(self):
        with self.lock:
            if os.path.exists(self.map_file_path):
                try:
                    with open(self.map_file_path, 'r', encoding='utf-8') as f:
                        return json.load(f)
                except (json.JSONDecodeError, IOError): return {}
            return {}
    def _save_internal(self, data_to_save):
        # Сохраняет карту под lock и публикует новое in-memory состояние только после успешной записи.
        with self.lock:
            self._save_unsafe(data_to_save)
    def _save_unsafe(self, data_to_save):
        # Атомарно сохраняет карту, когда внешний код уже удерживает lock.
        atomic_write_json(self.map_file_path, data_to_save, ensure_ascii=False, indent=2, sort_keys=True)
        self.data = data_to_save
    def _load_unsafe(self):
        # Читает свежую карту без изменения self.data до явного успешного commit пути.
        if os.path.exists(self.map_file_path):
            try:
                with open(self.map_file_path, 'r', encoding='utf-8') as f:
                    content = f.read()
                    if not content: return {} # Обработка пустого файла
                    return json.loads(content)
            except (json.JSONDecodeError, IOError):
                print(f"[WARN] Не удалось прочитать или распарсить файл карты проекта: {self.map_file_path}. Файл может быть поврежден.")
                return {}
        return {}
    def register_translation(self, original_internal_path, version_suffix, translated_relative_path):
        """Атомарно регистрирует одну версию перевода."""
        with self.lock:
            current_data = self._load_unsafe() # 1. Читаем свежие данные
            path1 = original_internal_path.replace('\\', '/')
            path2 = translated_relative_path.replace('\\', '/')
            if path1 not in current_data:
                current_data[path1] = {}
            current_data[path1][version_suffix] = path2
            self._save_unsafe(current_data) # 2. Сохраняем измененные данные
    def load_version_map(self):
        # Загружает glossary version map и скрывает только ожидаемые ошибки файла/JSON.
        """
        Загружает карту версий терминов (glossary_versions.json).
        Возвращает dict: { 'Original Term': [ {scope: [], override: {}}, ... ] }
        """
        version_file = os.path.join(self.project_folder, 'glossary_versions.json')
        with self.lock:
            if os.path.exists(version_file):
                try:
                    with open(version_file, 'r', encoding='utf-8') as f:
                        return json.load(f)
                except (json.JSONDecodeError, OSError):
                    return {}
            return {}
    def save_version_map(self, version_map):
        # Атомарно сохраняет карту версий глоссария.
        version_file = os.path.join(self.project_folder, 'glossary_versions.json')
        with self.lock:
            try:
                atomic_write_json(version_file, version_map, ensure_ascii=False, indent=2)
            except OSError as e:
                print(f"[ProjectManager] Ошибка сохранения версий: {e}")
    def load_project_glossary(self) -> list[dict]:
        # Загружает собственный glossary проекта, сохраняя совместимость с legacy dict-форматом.
        with self.lock:
            if not os.path.exists(self.project_glossary_path):
                return []
            try:
                with open(self.project_glossary_path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
            except (json.JSONDecodeError, OSError):
                return []
        if isinstance(data, list):
            return [dict(item) for item in data if isinstance(item, dict) and item.get('original')]
        if isinstance(data, dict):
            result = []
            for original, value in data.items():
                if isinstance(value, dict):
                    result.append({'original': original, **value})
                elif value is not None:
                    result.append({'original': original, 'rus': str(value), 'note': ''})
            return result
        return []
    def save_project_glossary(self, glossary: list[dict]):
        # Атомарно сохраняет только собственный glossary проекта без глобального объединения.
        clean_glossary = [dict(item) for item in (glossary or []) if isinstance(item, dict) and item.get('original')]
        with self.lock:
            atomic_write_json(self.project_glossary_path, clean_glossary, ensure_ascii=False, indent=2, sort_keys=True)
    def load_semantic_session_ledger(self) -> dict:
        # Ephemeral session canon derived from semantic preflight; never mutates project glossary.
        with self.lock:
            if not os.path.exists(self.semantic_session_ledger_path):
                return {}
            try:
                with open(self.semantic_session_ledger_path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
            except (json.JSONDecodeError, OSError):
                return {}
        return dict(data) if isinstance(data, dict) else {}

    def save_semantic_session_ledger(self, ledger: dict) -> None:
        clean = dict(ledger) if isinstance(ledger, dict) else {}
        with self.lock:
            atomic_write_json(self.semantic_session_ledger_path, clean, ensure_ascii=False, indent=2, sort_keys=True)

    def clear_semantic_session_ledger(self) -> None:
        with self.lock:
            try:
                os.remove(self.semantic_session_ledger_path)
            except FileNotFoundError:
                pass

    def load_project_non_terms(self) -> list[str]:
        # Загружает exact non-term keys проекта из отдельного persistent файла.
        with self.lock:
            if not os.path.exists(self.project_non_terms_path):
                return []
            try:
                with open(self.project_non_terms_path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
            except (json.JSONDecodeError, OSError):
                return []
        if isinstance(data, dict):
            data = list(data.keys())
        if not isinstance(data, list):
            return []
        seen = set()
        result = []
        for value in data:
            term = str(value).strip() if value is not None else ''
            if term and term not in seen:
                seen.add(term)
                result.append(term)
        return result
    def save_project_non_terms(self, non_terms: list[str]):
        # Атомарно сохраняет уникальные exact non-term keys проекта.
        seen = set()
        clean_non_terms = []
        for value in non_terms or []:
            term = str(value).strip() if value is not None else ''
            if term and term not in seen:
                seen.add(term)
                clean_non_terms.append(term)
        with self.lock:
            atomic_write_json(self.project_non_terms_path, clean_non_terms, ensure_ascii=False, indent=2)
    def invalidate_chapter_order_artifacts(self) -> dict:
        # Удаляет path/index-sensitive translator caches после ручной перестановки source chapter_index.
        removed = 0
        with self.lock:
            if os.path.isdir(self.chapter_context_dir):
                for root, _dirs, files in os.walk(self.chapter_context_dir):
                    for filename in files:
                        path = os.path.join(root, filename)
                        try:
                            os.remove(path)
                            removed += 1
                        except FileNotFoundError:
                            pass
            for path in (self.chapter_context_conflicts_path, self.semantic_session_ledger_path, self.glossary_map_path, self._get_size_cache_path()):
                try:
                    os.remove(path)
                    removed += 1
                except FileNotFoundError:
                    pass
            # Старые translated files имеют имя, производное от chapter path. После reorder такой путь
            # может указывать уже на другую source identity, поэтому legacy file recovery не должен их подхватить.
            mapped_files = {
                str(relative_path).replace('\\', '/')
                for versions in (self.data or {}).values()
                if isinstance(versions, dict)
                for relative_path in versions.values()
                if str(relative_path or '').strip()
            }
            for relative_path in mapped_files:
                path = os.path.join(self.project_folder, relative_path.replace('/', os.sep))
                try:
                    os.remove(path)
                    removed += 1
                except FileNotFoundError:
                    pass
            suffixes = tuple(api_config.all_translated_suffixes()) + ('_validated.html',)
            generated_name = re.compile(r'_(?:translated(?:_[^.]+)?|validated)\.(?:html?|xhtml)$', re.IGNORECASE)
            for root, _dirs, files in os.walk(self.project_folder):
                for filename in files:
                    if not (any(filename.endswith(suffix) for suffix in suffixes) or generated_name.search(filename)):
                        continue
                    path = os.path.join(root, filename)
                    try:
                        os.remove(path)
                        removed += 1
                    except FileNotFoundError:
                        pass
            atomic_write_json(self.map_file_path, {}, ensure_ascii=False, indent=2, sort_keys=True)
            self.data = {}
        return {"files_removed": removed}

    def _chapter_context_path(self, chapter_path: str) -> str:
        normalized = str(chapter_path or '').replace('\\', '/')
        digest = hashlib.sha256(normalized.encode('utf-8')).hexdigest()[:24]
        return os.path.join(self.chapter_context_dir, f'{digest}.json')

    def load_chapter_context(self, chapter_path: str) -> dict | None:
        # Loads one immutable source-derived chapter context snapshot by stable chapter path.
        context_path = self._chapter_context_path(chapter_path)
        with self.lock:
            if not os.path.exists(context_path):
                return None
            try:
                with open(context_path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
            except (json.JSONDecodeError, OSError, TypeError):
                return None
        if not isinstance(data, dict):
            return None
        stored_path = str(data.get('chapter_path') or '').replace('\\', '/')
        expected_path = str(chapter_path or '').replace('\\', '/')
        return dict(data) if stored_path == expected_path else None

    def load_chapter_contexts(self, chapter_paths) -> dict[str, dict]:
        # Loads only requested chapter snapshots; missing/stale validation stays with the caller.
        result = {}
        for chapter_path in chapter_paths or ():
            normalized = str(chapter_path or '').replace('\\', '/')
            if not normalized:
                continue
            snapshot = self.load_chapter_context(normalized)
            if snapshot is not None:
                result[normalized] = snapshot
        return result

    def save_chapter_context(self, chapter_path: str, snapshot: dict) -> None:
        # Persists one context snapshot atomically without rewriting the rest of the book memory.
        normalized = str(chapter_path or '').replace('\\', '/')
        if not normalized or not isinstance(snapshot, dict):
            raise ValueError('chapter_path and snapshot are required')
        payload = dict(snapshot)
        payload['chapter_path'] = normalized
        context_path = self._chapter_context_path(normalized)
        with self.lock:
            atomic_write_json(context_path, payload, ensure_ascii=False, indent=2, sort_keys=True)

    def load_chapter_context_conflicts(self) -> dict:
        # Loads the derived conflict registry. It is advisory diagnostics, never glossary authority.
        with self.lock:
            if not os.path.exists(self.chapter_context_conflicts_path):
                return {'schema_version': 1, 'chapters': {}}
            try:
                with open(self.chapter_context_conflicts_path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
            except (json.JSONDecodeError, OSError, TypeError):
                return {'schema_version': 1, 'chapters': {}}
        if not isinstance(data, dict):
            return {'schema_version': 1, 'chapters': {}}
        chapters = data.get('chapters')
        data['chapters'] = dict(chapters) if isinstance(chapters, dict) else {}
        data['schema_version'] = int(data.get('schema_version') or 1)
        return data

    def save_chapter_context_conflicts(
        self,
        chapter_path: str,
        *,
        context_fingerprint: str,
        glossary_fingerprint: str,
        conflict_fingerprint: str,
        conflicts: list[dict],
    ) -> None:
        # Replaces only one chapter's derived conflicts and never mutates glossary/context snapshots.
        normalized = str(chapter_path or '').replace('\\', '/')
        if not normalized:
            raise ValueError('chapter_path is required')
        clean_conflicts = [dict(item) for item in (conflicts or []) if isinstance(item, dict)]
        with self.lock:
            current = {'schema_version': 1, 'chapters': {}}
            if os.path.exists(self.chapter_context_conflicts_path):
                try:
                    with open(self.chapter_context_conflicts_path, 'r', encoding='utf-8') as f:
                        loaded = json.load(f)
                    if isinstance(loaded, dict):
                        current = loaded
                except (json.JSONDecodeError, OSError, TypeError):
                    pass
            chapters = current.get('chapters')
            if not isinstance(chapters, dict):
                chapters = {}
            chapters[normalized] = {
                'context_fingerprint': str(context_fingerprint or ''),
                'glossary_fingerprint': str(glossary_fingerprint or ''),
                'conflict_fingerprint': str(conflict_fingerprint or ''),
                'conflict_count': len(clean_conflicts),
                'conflicts': clean_conflicts,
                'updated_at': time.time(),
            }
            current = {
                'schema_version': 1,
                'updated_at': time.time(),
                'chapters': chapters,
            }
            atomic_write_json(
                self.chapter_context_conflicts_path,
                current,
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )

    def remove_translation(self, original_internal_path, version_suffix):
        """Атомарно удаляет одну версию перевода."""
        with self.lock:
            current_data = self._load_unsafe()
            path1 = original_internal_path.replace('\\', '/')
            if path1 in current_data and version_suffix in current_data[path1]:
                del current_data[path1][version_suffix]
                if not current_data[path1]:
                    del current_data[path1]
            self._save_unsafe(current_data)
    def cleanup_dead_entries(self, dead_entries: list):
        """Атомарно удаляет СПИСОК "мертвых" записей за одну операцию."""
        with self.lock:
            current_data = self._load_unsafe()
            for original_path, suffix, _ in dead_entries:
                original_path_norm = original_path.replace('\\', '/')
                if original_path_norm in current_data and suffix in current_data[original_path_norm]:
                    del current_data[original_path_norm][suffix]
                    if not current_data[original_path_norm]:
                        del current_data[original_path_norm]
            self._save_unsafe(current_data)
    def register_multiple_translations(self, entries_to_add: list):
        """Атомарно добавляет СПИСОК записей за одну операцию."""
        with self.lock:
            current_data = self._load_unsafe()
            for original_path, suffix, rel_path in entries_to_add:
                original_path = original_path.replace('\\', '/')
                rel_path = rel_path.replace('\\', '/')
                if original_path not in current_data:
                    current_data[original_path] = {}
                current_data[original_path][suffix] = rel_path
            self._save_unsafe(current_data)
    # --- ПУБЛИЧНЫЕ ПОТОКОБЕЗОПАСНЫЕ МЕТОДЫ ---
    def get_full_map(self):
        # Возвращает изолированный snapshot карты, который нельзя использовать для обхода lock/commit path.
        """
        Возвращает полную карту переводов.
        Если карта еще не загружена, загружает ее.
        Потокобезопасно.
        """
        with self.lock:
            return {original_path: versions.copy() for original_path, versions in self.data.items()}
    def reload_data_from_disk(self):
        """Принудительно и безопасно перезагружает данные из файла."""
        with self.lock:
            self.data = self._load_unsafe()
        print("[PROJECT_MAP] Данные карты проекта были принудительно перезагружены с диска.")
    def save(self):
        """Безопасно сохраняет текущее состояние данных из памяти на диск."""
        with self.lock:
            self._save_unsafe(self.data)
    def get_all_originals(self):
        from .epub_tools import extract_number_from_path
        with self.lock: return sorted(list(self.data.keys()), key=extract_number_from_path)
    def get_versions_for_original(self, original_internal_path: str):
        with self.lock:
            path1 = original_internal_path.replace('\\', '/')
            return self.data.get(path1, {}).copy()
    def validate_map_with_filesystem(self):
        dead_entries = []
        with self.lock:
            data_to_check = self.data
            for original_path, versions in data_to_check.items():
                for suffix, rel_path in versions.items():
                    full_path = os.path.join(self.project_folder, rel_path)
                    if not os.path.exists(full_path):
                        dead_entries.append((original_path, suffix, rel_path))
        return dead_entries
    def _build_epub_structure_map(self, epub_path):
        # Читает HTML/XHTML структуру EPUB без утечки внешнего file handle.
        """Читает EPUB и возвращает set полных внутренних путей ко всем HTML-файлам."""
        structure_set = set()
        try:
            with open(epub_path, 'rb') as epub_file:
                with zipfile.ZipFile(epub_file, 'r') as epub_zip:
                    for name in epub_zip.namelist():
                        if name.lower().endswith(('.html', '.xhtml', '.htm')) and not name.startswith('__MACOSX'):
                            structure_set.add(name.replace('\\', '/'))
        except (OSError, zipfile.BadZipFile) as e:
            print(f"[ERROR] Не удалось прочитать EPUB для построения карты: {e}")
        return structure_set
    # --- ИЗМЕНЕНИЕ: _build_filesystem_map теперь возвращает простой set ---
    def _build_filesystem_map(self):
        """
        Сканирует файловую систему проекта и возвращает простой set
        относительных путей ко всем найденным файлам-переводам.
        """
        from ..api import config as api_config
        all_possible_suffixes = api_config.all_translated_suffixes() + ['_validated.html']
        files_set = set()
        for root, _, files in os.walk(self.project_folder):
            for filename in files:
                if any(filename.endswith(s) for s in all_possible_suffixes):
                    relative_path = os.path.relpath(os.path.join(root, filename), self.project_folder)
                    files_set.add(relative_path.replace('\\', '/'))
        return files_set
    # --- ИЗМЕНЕНИЕ: Вся логика сопоставления теперь в find_untracked_files ---
    def find_untracked_files(self, original_epub_path):
        """
        Находит незарегистрированные файлы, сравнивая set'ы файлов из EPUB и ФС.
        Версия 14.0: Симметричные сборщики данных.
        """
        if not os.path.exists(original_epub_path): return []
        from ..api import config as api_config
        all_possible_suffixes = api_config.all_translated_suffixes() + ['_validated.html']
        untracked_files_list = []
        # 1. Получаем два простых set'а
        epub_files = self._build_epub_structure_map(original_epub_path)
        fs_files = self._build_filesystem_map()
        with self.lock:
            current_project_map = self.data
        # 2. Создаем карту всех зарегистрированных файлов для быстрой проверки
        registered_files = set()
        for versions in current_project_map.values():
            for rel_path in versions.values():
                registered_files.add(rel_path.replace('\\', '/'))
        # 3. Находим файлы, которые есть на диске, но не зарегистрированы
        unregistered_files_on_disk = fs_files - registered_files
        if not unregistered_files_on_disk:
            return [] # Оптимизация: если все файлы на диске учтены, дальше не идем
        # 4. Теперь самая сложная часть: для каждого "беспризорника" найти его "родителя" в EPUB
        # Создаем удобную структуру для поиска оригиналов
        # {'OEBPS/Text/chapter1': 'OEBPS/Text/chapter1.xhtml', …}
        epub_base_map = {os.path.splitext(f)[0]: f for f in epub_files}
        for file_path in unregistered_files_on_disk:
            # `file_path` - это, например, "OEBPS/Text/chapter1_translated.html"
            # Ищем, каким суффиксом он заканчивается
            file_suffix = next((s for s in all_possible_suffixes if file_path.endswith(s)), None)
            if not file_suffix:
                continue # На всякий случай
            # Получаем базовый путь без суффикса
            # "OEBPS/Text/chapter1_translated.html" -> "OEBPS/Text/chapter1"
            base_path = file_path[:-len(file_suffix)]
            # Ищем этот базовый путь в нашей карте оригиналов
            original_internal_path = epub_base_map.get(base_path)
            if original_internal_path:
                # Нашли!
                untracked_files_list.append((original_internal_path, file_suffix, file_path))
        return untracked_files_list
    def load_glossary_generation_map(self) -> set:
        """
        Потокобезопасно загружает список глав, для которых уже был сгенерирован глоссарий.
        Возвращает set для быстрой проверки.
        """
        with self.lock:
            if not os.path.exists(self.glossary_map_path):
                return set()
            try:
                with open(self.glossary_map_path, 'r', encoding='utf-8') as f:
                    content = f.read()
                    if not content.strip():
                        return set()
                    # JSON хранит список, мы конвертируем в set для эффективности
                    return set(json.loads(content))
            except (json.JSONDecodeError, IOError, TypeError):
                # В случае ошибки возвращаем пустой set, чтобы не прерывать работу
                print(f"[WARN] Не удалось прочитать или обработать файл карты глоссария: {self.glossary_map_path}")
                return set()
    def save_glossary_generation_map(self, generated_chapters_set: set):
        # Атомарно сохраняет отсортированную карту уже обработанных глав.
        with self.lock:
            data_to_save = sorted(list(generated_chapters_set))
            try:
                atomic_write_json(self.glossary_map_path, data_to_save, ensure_ascii=False, indent=2)
                print(f"[INFO] Карта сгенерированного глоссария ({len(data_to_save)} глав) сохранена.")
            except (OSError, TypeError, ValueError) as e:
                print(f"[ERROR] Не удалось сохранить файл карты глоссария: {e}")
    def _get_size_cache_path(self):
        """Возвращает путь к файлу кэша размеров глав."""
        return os.path.join(self.project_folder, 'chapter_size_cache.json')
    def load_size_cache(self):
        """Потокобезопасно загружает кэш размеров глав."""
        with self.lock:
            cache_path = self._get_size_cache_path()
            if os.path.exists(cache_path):
                try:
                    with open(cache_path, 'r', encoding='utf-8') as f:
                        return json.load(f)
                except (json.JSONDecodeError, IOError):
                    return None # Возвращаем None при ошибке, чтобы инициировать пересчет
            return None
    def save_size_cache(self, cache_data):
        # Атомарно сохраняет кэш размеров глав.
        with self.lock:
            cache_path = self._get_size_cache_path()
            try:
                atomic_write_json(cache_path, cache_data, ensure_ascii=False, indent=2)
            except (OSError, TypeError, ValueError) as e:
                print(f"[ERROR] Не удалось сохранить кэш размеров глав: {e}")