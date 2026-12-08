from __future__ import annotations

from ...api import config as api_config
from ..atomic_io import atomic_write_json
import json
import os
import time


class PresetsOperations:
    def _generic_loader(self, key, default=None):
        with self.file_lock: return self._cache.get(key, default)


    def _generic_saver(self, key, value):
        # Сохраняет generic setting в cache и debounce-ит фоновую запись.
        with self.file_lock:
            self._cache[key] = value
            self._request_save()
        return True


    def _check_and_reset_limits_in_cache(self):
        """[Под замком] Проверяет и сбрасывает лимиты прямо в кэше."""
        changed = False
        # Работаем с кэшем напрямую, так как мы под замком
        for key_info in self._cache.get('api_keys_with_status', []):
            if 'status_by_model' in key_info:
                # list() для создания копии, чтобы избежать ошибки изменения размера во время итерации
                for model_id in list(key_info['status_by_model'].keys()):
                    # ВЫЗЫВАЕМ МЕТОД У SELF, А НЕ У SELF.SETTINGS_MANAGER
                    if not self.is_key_limit_active(key_info, model_id):
                        # Проверяем, есть ли что сбрасывать
                        if key_info['status_by_model'][model_id].get("exhausted_at") is not None:
                            changed = True
                            key_info['status_by_model'][model_id]["exhausted_at"] = None
                            key_info['status_by_model'][model_id]["exhausted_level"] = 0
        return changed


    def get_custom_prompt(self): return self._generic_loader('custom_prompt', '')


    def save_custom_prompt(self, prompt): return self._generic_saver('custom_prompt', prompt)


    def get_last_settings(self):
        # Возвращает последний session snapshot с литературным default temperature для новых установок.
        with self.file_lock:
            return {
                'output_folder': self._cache.get('last_output_folder', ''),
                'model': self._cache.get('last_model', api_config.default_model_name()),
                'temperature': self._cache.get('last_temperature', 0.5),
                'rpm_limit': self._cache.get('last_concurrent_requests', 10),
                'chunking': self._cache.get('last_chunking', True),
                'dynamic_glossary': self._cache.get('last_dynamic_glossary', True),
                'system_instruction': self._cache.get('last_system_instruction', False),
                'thinking_enabled': self._cache.get('last_thinking_enabled', False),
                'thinking_budget': self._cache.get('last_thinking_budget', -1),
            }


    def save_last_settings(self, **kwargs):
        # Обновляет last_* cache и переносит persistence из GUI thread в background saver.
        with self.file_lock:
            for key, value in kwargs.items():
                self._cache[f'last_{key}'] = value
            self._request_save()
        return True


    def clear_key_exhaustion_status(self, key_to_clear, model_id):
        # "Отбелить" сбрасывает и model quota, и provider-auth rejection, чтобы ключ можно было перепроверить.
        if not model_id: return False
        was_cleared = False
        with self.file_lock:
            for key_info in self._cache.get('api_keys_with_status', []):
                if key_info['key'] == key_to_clear:
                    model_status = self._get_status_for_model(key_info, model_id)
                    if model_status.get("exhausted_at") is not None:
                        model_status["exhausted_at"] = None
                        model_status["exhausted_level"] = 0
                        was_cleared = True
                    auth = key_info.get("auth_status") if isinstance(key_info.get("auth_status"), dict) else {}
                    if str(auth.get("state") or "unverified").lower() == "rejected":
                        key_info["auth_status"] = {
                            "state": "unverified",
                            "reason": "manual_reset",
                            "http_status": None,
                            "updated_at": time.time(),
                        }
                        was_cleared = True
                    break
            if was_cleared:
                self._request_save()
        if was_cleared:
            self._post_event('key_statuses_updated')
        return was_cleared


    def _get_path_for_preset_type(self, preset_type: str) -> str:
        """Вспомогательный метод для получения пути к файлу пресетов."""
        filename_map = {
            "prompt": "prompts.json", "glossary": "glossary_prompts.json",
            "correction": "correction_prompts.json", "untranslated": "untranslated_prompts.json",
            "system": "system_prompts.json", "exceptions": "word_exceptions.json"
        }
        filename = filename_map.get(preset_type, "prompts.json")
        return os.path.join(self.config_dir, filename)


    def load_presets_by_type(self, preset_type: str):
        path = self._get_path_for_preset_type(preset_type)
        if os.path.exists(path):
            try:
                with open(path, 'r', encoding='utf-8') as f: return json.load(f)
            except (json.JSONDecodeError, IOError): return {}
        return {}


    def save_presets_by_type(self, preset_type: str, presets_dict: dict):
        # Сохраняет preset через общий crash-safe JSON primitive.
        path = self._get_path_for_preset_type(preset_type)
        try:
            atomic_write_json(path, presets_dict, ensure_ascii=False, indent=2, sort_keys=True)
            return True
        except (OSError, TypeError, ValueError): return False


    def load_named_prompts(self): return self.load_presets_by_type('prompt')


    def save_named_prompts(self, d): return self.save_presets_by_type('prompt', d)


    def load_glossary_prompts(self): return self.load_presets_by_type('glossary')


    def save_glossary_prompts(self, d): return self.save_presets_by_type('glossary', d)


    def load_correction_prompts(self): return self.load_presets_by_type('correction')


    def save_correction_prompts(self, d): return self.save_presets_by_type('correction', d)


    def load_untranslated_prompts(self): return self.load_presets_by_type('untranslated')


    def save_untranslated_prompts(self, d): return self.save_presets_by_type('untranslated', d)


    def load_system_prompts(self): return self.load_presets_by_type('system')


    def save_system_prompts(self, d): return self.save_presets_by_type('system', d)


    def load_word_exceptions_presets(self): return self.load_presets_by_type('exceptions')


    def save_word_exceptions_presets(self, d): return self.save_presets_by_type('exceptions', d)


    def get_last_prompt_preset_name(self): return self._generic_loader('last_prompt_preset', None)


    def save_last_prompt_preset_name(self, name): return self._generic_saver('last_prompt_preset', name)


    def get_last_glossary_prompt_text(self): return self._generic_loader('last_glossary_prompt_text', api_config.default_glossary_prompt())


    def save_last_glossary_prompt_text(self, text): return self._generic_saver('last_glossary_prompt_text', text)


    def get_last_glossary_prompt_preset_name(self): return self._generic_loader('last_glossary_prompt_preset', None)


    def save_last_glossary_prompt_preset_name(self, name): return self._generic_saver('last_glossary_prompt_preset', name)


    def get_last_word_exceptions_text(self): return self._generic_loader('last_word_exceptions_text', "")


    def save_last_word_exceptions_text(self, text): return self._generic_saver('last_word_exceptions_text', text)


    def load_proxy_settings(self): return self._generic_loader("proxy_settings", {})


    def get_last_correction_prompt_text(self): return self._generic_loader('last_correction_prompt_text', api_config.default_correction_prompt())


    def save_last_correction_prompt_text(self, text): return self._generic_saver('last_correction_prompt_text', text)


    def get_last_correction_prompt_preset_name(self): return self._generic_loader('last_correction_prompt_preset', None)


    def save_last_correction_prompt_preset_name(self, name): return self._generic_saver('last_correction_prompt_preset', name)


    def get_last_untranslated_prompt_text(self): return self._generic_loader('last_untranslated_prompt_text', api_config.default_untranslated_prompt())


    def save_last_untranslated_prompt_text(self, text): return self._generic_saver('last_untranslated_prompt_text', text)


    def get_last_untranslated_prompt_preset_name(self): return self._generic_loader('last_untranslated_prompt_preset', None)


    def save_last_untranslated_prompt_preset_name(self, name): return self._generic_saver('last_untranslated_prompt_preset', name)


    def get_last_system_prompt_text(self): return self._generic_loader('last_system_prompt_text', "")


    def save_last_system_prompt_text(self, text): return self._generic_saver('last_system_prompt_text', text)


    def get_last_system_prompt_preset_name(self): return self._generic_loader('last_system_prompt_preset', None)


    def save_last_system_prompt_preset_name(self, name): return self._generic_saver('last_system_prompt_preset', name)


    def save_proxy_settings(self, proxy_settings_dict):
        # Применяет proxy settings через event немедленно, а persistence выполняет background saver.
        with self.file_lock:
            self._cache["proxy_settings"] = proxy_settings_dict
            self._request_save()
        self._post_event('proxy_settings_changed', proxy_settings_dict)
        return True


    def load_full_session_settings(self):
        return self._generic_loader('last_full_session', {})


    def save_full_session_settings(self, session_dict):
        return self._generic_saver('last_full_session', session_dict)


    def _save_unsafe(self, data_to_save):
        # Санитизирует настройки и сохраняет их через общий crash-safe JSON primitive.
        def sanitize_keys(data):
            # Приводит ключи словарей к строкам перед sort_keys=True.
            if isinstance(data, dict):
                return {str(k): sanitize_keys(v) for k, v in data.items()}
            elif isinstance(data, list):
                return [sanitize_keys(i) for i in data]
            else:
                return data
        try:
            safe_data = sanitize_keys(data_to_save)
            for key_info in safe_data.get('api_keys_with_status', []) if isinstance(safe_data, dict) else []:
                for model_status in (key_info.get('status_by_model') or {}).values():
                    if isinstance(model_status, dict):
                        model_status['requests'] = []
        except Exception as e:
            print(f"[SettingsManager] Ошибка санитизации: {e}")
            safe_data = data_to_save
        try:
            atomic_write_json(self.config_file, safe_data, ensure_ascii=False, indent=2, sort_keys=True)
        except (TypeError, ValueError) as e:
            print(f"[SettingsManager CRITICAL] Ошибка генерации JSON: {e}")
            raise
        except Exception as e:
            print(f"[SettingsManager CRITICAL] Не удалось записать файл настроек: {e}")
            raise


    def _load_unsafe(self):
        if not os.path.exists(self.config_file): return {}
        encodings_to_try = ['utf-8', 'cp1251', 'cp866']
        for encoding in encodings_to_try:
            try:
                with open(self.config_file, 'r', encoding=encoding) as f: content = f.read()
                if not content.strip(): return {}
                data_to_load = json.loads(content)
                if encoding != 'utf-8':
                    print(f"[SettingsManager] ВНИМАНИЕ: Файл настроек был в кодировке {encoding}. Конвертирую в UTF-8...")
                    try:
                        self._save_unsafe(data_to_load)
                        print("[SettingsManager] Файл настроек успешно вылечен.")
                    except Exception as e:
                        print(f"[SettingsManager] ОШИБКА: Не удалось пересохранить файл в UTF-8: {e}")
                return data_to_load
            except (UnicodeDecodeError, json.JSONDecodeError): continue
            except Exception as e:
                print(f"[SettingsManager WARN] Не удалось прочитать файл настроек с кодировкой {encoding}: {e}")
                continue
        print(f"[SettingsManager CRITICAL] Не удалось прочитать или распарсить файл {self.config_file}. Файл может быть поврежден. Возвращаю пустые настройки.")
        return {}
