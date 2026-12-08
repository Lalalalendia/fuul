from __future__ import annotations

import json
import os
import unicodedata

from full_cycle_app.translation.gemini.utils.glossary_enforcement import infer_enforcement
from full_cycle_app.sources.normalization import (
    learn_timotxt_hangul_mapping,
    merge_hangul_mappings,
    normalize_glossary_key,
)


class ProjectsOperations:
    def save_ui_state(self, ui_state_dict):
        # Обновляет UI state в cache и не блокирует интерфейс синхронной записью settings.json.
        with self.file_lock:
            self._cache.update(ui_state_dict)
            self._request_save()
        return True


    def _normalize_project_history(self, history_list) -> tuple[list[dict], bool]:
        # Дополняет project registry только флагом участия в общем glossary.
        normalized = []
        changed = False
        for raw_project in history_list or []:
            if not isinstance(raw_project, dict):
                changed = True
                continue
            project = dict(raw_project)
            if 'glossary_enabled_globally' not in project:
                project['glossary_enabled_globally'] = True
                changed = True
            normalized.append(project)
        return normalized, changed


    def load_project_history(self):
        # Возвращает нормализованный registry и сохраняет миграцию в фоне без UI I/O.
        with self.file_lock:
            history, changed = self._normalize_project_history(self._cache.get('project_history', []))
            if changed:
                self._cache['project_history'] = history
                self._request_save()
            return [dict(project) for project in history]


    def save_project_history(self, history_list):
        # Сохраняет нормализованный project registry без исторического лимита в 30 проектов.
        history, _ = self._normalize_project_history(history_list)
        return self._generic_saver('project_history', history)


    def add_to_project_history(self, epub_path, output_folder):
        # Регистрирует проект в cache и сохраняет registry фоново.
        if not epub_path or not output_folder: return
        with self.file_lock:
            history, _ = self._normalize_project_history(self._cache.get('project_history', []))
            project_to_move = next((p for p in history if p.get('epub_path') == epub_path and p.get('output_folder') == output_folder), None)
            if project_to_move:
                history.remove(project_to_move)
                new_project_entry = project_to_move
            else:
                epub_name = os.path.splitext(os.path.basename(epub_path))[0]
                folder_name = os.path.basename(os.path.normpath(output_folder))
                project_name = f"{epub_name} - {folder_name}"
                normalized_path = os.path.normcase(os.path.abspath(os.path.normpath(str(output_folder))))
                sibling = next((p for p in history if p.get('output_folder') and os.path.normcase(os.path.abspath(os.path.normpath(str(p['output_folder'])))) == normalized_path), None)
                new_project_entry = {
                    "name": project_name,
                    "epub_path": epub_path,
                    "output_folder": output_folder,
                    "glossary_enabled_globally": sibling.get('glossary_enabled_globally', True) if sibling else True,
                }
            history.insert(0, new_project_entry)
            self._cache['project_history'] = history
            self._request_save()


    def set_project_glossary_enabled(self, output_folder: str, enabled: bool) -> bool:
        # Меняет global glossary toggle в cache и откладывает persistence.
        if not output_folder:
            return False
        target = os.path.normcase(os.path.abspath(os.path.normpath(str(output_folder))))
        updated = False
        with self.file_lock:
            history, _ = self._normalize_project_history(self._cache.get('project_history', []))
            for project in history:
                folder = project.get('output_folder')
                if folder and os.path.normcase(os.path.abspath(os.path.normpath(str(folder)))) == target:
                    project['glossary_enabled_globally'] = bool(enabled)
                    updated = True
            if updated:
                self._cache['project_history'] = history
                self._request_save()
        return updated


    def _load_project_glossary_file(self, output_folder: str) -> list[dict]:
        # Читает project_glossary.json без создания project manager и его побочных persistent ресурсов.
        path = os.path.join(output_folder, 'project_glossary.json')
        if not os.path.isfile(path):
            return []
        try:
            with open(path, 'r', encoding='utf-8') as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError):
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


    def _load_project_non_terms_file(self, output_folder: str) -> list[str]:
        # Читает exact project non-terms из отдельного файла и нормализует только контейнерный формат.
        path = os.path.join(output_folder, 'project_non_terms.json')
        if not os.path.isfile(path):
            return []
        try:
            with open(path, 'r', encoding='utf-8') as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError):
            return []
        if isinstance(data, dict):
            data = list(data.keys())
        return [str(value).strip() for value in data if value is not None and str(value).strip()] if isinstance(data, list) else []


    def build_timotxt_normalization_mapping(self, current_glossary=None) -> dict:
        # Learns from persisted glossary history and retains previously accepted audit mappings.
        # No HTTP/model call; conflicts between old and newly learned targets fail closed.
        corpus: list[dict] = []
        seed_mappings: list[dict[str, str]] = []
        project_no = 0
        for project in self.load_project_history():
            folder = project.get('output_folder')
            if not folder or not project.get('glossary_enabled_globally', True):
                continue
            project_no += 1
            for entry in self._load_project_glossary_file(folder):
                row = dict(entry)
                row.setdefault('project_id', project_no)
                corpus.append(row)
            audit_path = os.path.join(folder, 'timotxt_normalization_map.json')
            if os.path.isfile(audit_path):
                try:
                    with open(audit_path, 'r', encoding='utf-8') as f:
                        audit_data = json.load(f)
                except (OSError, json.JSONDecodeError):
                    audit_data = {}
                if isinstance(audit_data, dict) and isinstance(audit_data.get('mapping'), dict):
                    seed_mappings.append(dict(audit_data.get('mapping') or {}))
        if isinstance(current_glossary, dict):
            current_glossary = [
                {'original': original, **value} if isinstance(value, dict) else {'original': original, 'rus': str(value), 'note': ''}
                for original, value in current_glossary.items()
            ]
        for entry in current_glossary or []:
            if not isinstance(entry, dict):
                continue
            row = dict(entry)
            row.setdefault('project_id', 0)
            corpus.append(row)
        learned = learn_timotxt_hangul_mapping(corpus)
        merged = merge_hangul_mappings(*seed_mappings, dict(learned.get('mapping') or {}))
        return {
            **dict(learned),
            'mapping': dict(merged.get('mapping') or {}),
            'mapping_size': int(merged.get('mapping_size') or 0),
            'fingerprint': str(merged.get('fingerprint') or ''),
            'persisted_mapping_sources': len(seed_mappings),
            'merge_conflicts': dict(merged.get('conflicts') or {}),
        }

    def build_effective_glossary_context(self, current_output_folder: str, current_glossary=None) -> tuple[dict, list[str]]:
        # Собирает runtime glossary/non-terms из enabled проектов, оставляя текущий проект локальным authority.
        def normalize_key(value):
            # Нормализует source key только для дедупликации и conflict detection.
            return unicodedata.normalize('NFKC', str(value).strip()).casefold()
        normalization_report = self.build_timotxt_normalization_mapping(current_glossary=current_glossary)
        normalization_mapping = dict(normalization_report.get('mapping') or {})
        current_folder = os.path.normcase(os.path.abspath(os.path.normpath(str(current_output_folder)))) if current_output_folder else ''
        external = {}
        non_terms = {}
        positive_glossary_keys = set()
        seen_project_folders = set()
        for project in self.load_project_history():
            folder = project.get('output_folder')
            if not folder:
                continue
            normalized_folder = os.path.normcase(os.path.abspath(os.path.normpath(str(folder))))
            if normalized_folder in seen_project_folders:
                continue
            seen_project_folders.add(normalized_folder)
            if normalized_folder == current_folder or not project.get('glossary_enabled_globally', True):
                continue
            for entry in self._load_project_glossary_file(folder):
                original_raw = str(entry.get('original', '')).strip()
                normalized_key = normalize_glossary_key(original_raw, normalization_mapping, require_fully_clean=True)
                original = str(normalized_key.get('normalized') or original_raw).strip() if normalized_key.get('changed') else original_raw
                target = str(entry.get('rus') or entry.get('translation') or '').strip()
                if not original or not target:
                    continue
                if len(original) == 1 and (0x3400 <= ord(original) <= 0x9FFF or 0xF900 <= ord(original) <= 0xFAFF or 0x20000 <= ord(original) <= 0x323AF):
                    continue
                key = normalize_key(original)
                positive_glossary_keys.add(key)
                target_key = unicodedata.normalize('NFKC', target)
                record = external.setdefault(key, {'original': original, 'targets': {}, 'sources': []})
                record['targets'].setdefault(target_key, target)
                record['sources'].append({
                    'project_name': str(project.get('name') or ''),
                    'output_folder': str(folder),
                    'target': target,
                    'note': str(entry.get('note') or ''),
                    'timestamp': entry.get('timestamp'),
                    'source_original_raw': original_raw if original_raw != original else '',
                })
            for term in self._load_project_non_terms_file(folder):
                non_terms.setdefault(normalize_key(term), term)
        effective = {}
        effective_keys = {}
        for key, record in external.items():
            if len(record['targets']) != 1:
                continue
            target = next(iter(record['targets'].values()))
            effective[record['original']] = {
                'rus': target, 'note': '', 'scope': 'global', 'authority': 'advisory',
                'provenance': {
                    'kind': 'cross_project_consensus', 'source_count': len(record['sources']),
                    'sources': record['sources'], 'evidence': None,
                },
            }
            effective_keys[key] = record['original']
        local_glossary = current_glossary if current_glossary is not None else self._load_project_glossary_file(current_output_folder)
        if isinstance(local_glossary, dict):
            local_glossary = [
                {'original': original, **value} if isinstance(value, dict) else {'original': original, 'rus': str(value), 'note': ''}
                for original, value in local_glossary.items()
            ]
        for entry in local_glossary or []:
            if not isinstance(entry, dict):
                continue
            original_raw = str(entry.get('original', '')).strip()
            normalized_key = normalize_glossary_key(original_raw, normalization_mapping, require_fully_clean=True)
            original = str(normalized_key.get('normalized') or original_raw).strip() if normalized_key.get('changed') else original_raw
            target = str(entry.get('rus') or entry.get('translation') or '').strip()
            if not original or not target:
                continue
            key = normalize_key(original)
            positive_glossary_keys.add(key)
            previous_original = effective_keys.get(key)
            if previous_original and previous_original != original:
                effective.pop(previous_original, None)
            provenance = entry.get('provenance') if isinstance(entry.get('provenance'), dict) else {
                'kind': 'project', 'output_folder': str(current_output_folder or ''),
                'timestamp': entry.get('timestamp'), 'evidence': None,
            }
            if original_raw != original:
                provenance = dict(provenance)
                provenance['source_normalization'] = {
                    'raw_original': original_raw,
                    'method': 'timotxt_glossary_parallel_evidence',
                    'mapping_fingerprint': str(normalization_report.get('fingerprint') or ''),
                }
            note = str(entry.get('note') or '')
            enforcement = infer_enforcement(
                original, target, note, provenance, explicit=str(entry.get('enforcement') or '')
            )
            effective[original] = {
                'rus': target, 'note': note, 'scope': 'project', 'authority': 'required',
                'enforcement': enforcement,
                'provenance': provenance,
            }
            effective_keys[key] = original
        if current_output_folder:
            for term in self._load_project_non_terms_file(current_output_folder):
                non_terms[normalize_key(term)] = term
        effective_non_terms = [term for key, term in non_terms.items() if key not in positive_glossary_keys]
        effective_non_terms.sort(key=lambda value: (unicodedata.normalize('NFKC', value).casefold(), value))
        return effective, effective_non_terms

