from __future__ import annotations

from .timezone_support import PYTZ_AVAILABLE
from .locking import _settings_process_lock
from ...api import config as api_config
import copy
from datetime import datetime
import os
from PyQt6.QtCore import pyqtSlot
from .timezone_support import pytz
import threading
import time
from datetime import timedelta
from datetime import timezone


class PersistenceOperations:
    def _load_from_disk_unsafe(self):
        """[Под замком] Читает файл с диска и обновляет кэш."""
        self._cache = self._load_unsafe()
        self._migrate_keys_in_cache()


    def _request_window_start(self, policy, now=None):
        # Возвращает начало текущего provider reset window как epoch seconds.
        now = float(time.time() if now is None else now)
        policy = dict(policy or {})
        if policy.get('type') == 'rolling':
            try:
                duration_hours = float(policy.get('duration_hours', 24) or 24)
            except (TypeError, ValueError):
                duration_hours = 24.0
            return now - (max(0.0, duration_hours) * 3600.0)
        if policy.get('type') == 'daily' and PYTZ_AVAILABLE:
            try:
                tz = pytz.timezone(policy.get('timezone') or 'UTC')
                now_in_tz = datetime.fromtimestamp(now, tz=timezone.utc).astimezone(tz)
                last_reset = now_in_tz.replace(
                    hour=int(policy.get('reset_hour', 0) or 0),
                    minute=int(policy.get('reset_minute', 1) or 0),
                    second=0,
                    microsecond=0,
                )
                if last_reset > now_in_tz:
                    last_reset -= timedelta(days=1)
                return float(last_reset.timestamp())
            except Exception:
                pass
        return now - (24.0 * 3600.0)


    def _provider_budget_spec(self, key_info, model_id):
        provider_id = str((key_info or {}).get('provider') or 'default')
        provider_config = api_config.api_providers().get(provider_id, {})
        policy = provider_config.get('reset_policy', api_config.default_reset_policy())
        shared = bool(provider_config.get('shared_request_counter', False))
        provider_model_ids = tuple(
            str(model_data.get('id') or '')
            for model_data in provider_config.get('models', {}).values()
            if str(model_data.get('id') or '')
        )
        if not provider_model_ids and model_id:
            provider_model_ids = (str(model_id),)
        return provider_id, provider_config, policy, shared, provider_model_ids


    def _ledger_request_count(self, key_info, model_id, *, now=None):
        key = str((key_info or {}).get('key') or '')
        if not key or not model_id:
            return 0
        provider_id, _, policy, shared, provider_model_ids = self._provider_budget_spec(key_info, model_id)
        return self._rpd_ledger.count_requests(
            key,
            since=self._request_window_start(policy, now=now),
            model_id=str(model_id),
            provider=provider_id,
            shared_request_counter=shared,
            provider_model_ids=provider_model_ids,
        )


    def _migrate_legacy_rpd_history_unsafe(self):
        # Однократно переносит request timestamps из settings.json в SQLite WAL и очищает JSON hot history.
        touched = False
        imported = 0
        for key_info in self._cache.get('api_keys_with_status', []):
            key = str(key_info.get('key') or '')
            provider = str(key_info.get('provider') or 'default')
            for model_id, model_status in (key_info.get('status_by_model') or {}).items():
                if not isinstance(model_status, dict):
                    continue
                requests = list(model_status.get('requests') or [])
                if requests:
                    imported += self._rpd_ledger.import_legacy_records(
                        key, provider=provider, model_id=str(model_id), records=requests
                    )
                    touched = True
                if 'requests' in model_status:
                    model_status['requests'] = []
                    touched = True
        if touched:
            self._save_to_disk_unsafe()
            print(f"[SettingsManager] RPD history migrated to SQLite WAL: {imported} request(s).")


    def _publish_rpd_snapshot_unsafe(self):
        # Публикует compact immutable counts; request history живет в SQLite и сюда не копируется.
        snapshot = {}
        now = time.time()
        for item in self._cache.get('api_keys_with_status', []):
            key = str(item.get('key') or '')
            if not key:
                continue
            provider_id, provider_config, policy, shared, provider_model_ids = self._provider_budget_spec(item, None)
            configured_model_ids = set(provider_model_ids)
            configured_model_ids.update(str(x) for x in (item.get('status_by_model') or {}).keys() if str(x))
            counts_by_model = {}
            shared_count = 0
            if shared:
                probe_model = next(iter(configured_model_ids), '')
                if probe_model:
                    shared_count = self._rpd_ledger.count_requests(
                        key,
                        since=self._request_window_start(policy, now=now),
                        model_id=probe_model,
                        provider=provider_id,
                        shared_request_counter=True,
                        provider_model_ids=provider_model_ids,
                    )
            else:
                since = self._request_window_start(policy, now=now)
                for model_id in configured_model_ids:
                    counts_by_model[model_id] = self._rpd_ledger.count_requests(
                        key,
                        since=since,
                        model_id=model_id,
                        provider=provider_id,
                        shared_request_counter=False,
                        provider_model_ids=provider_model_ids,
                    )
            snapshot[key] = {
                'key': key,
                'provider': provider_id,
                'counts_by_model': counts_by_model,
                'shared_count': int(shared_count),
                'shared_request_counter': shared,
            }
        with self._rpd_snapshot_lock:
            self._rpd_key_snapshot = snapshot


    def _update_rpd_snapshot_after_consume(self, key, model_id, new_count):
        with self._rpd_snapshot_lock:
            item = self._rpd_key_snapshot.get(str(key))
            if item is None:
                return
            if item.get('shared_request_counter'):
                item['shared_count'] = int(new_count or 0)
            else:
                item.setdefault('counts_by_model', {})[str(model_id)] = int(new_count or 0)


    def _save_to_disk_unsafe(self):
        # Синхронно сохраняет live cache под process-wide disk mutex и cross-process OS lock.
        with self._disk_save_lock:
            with _settings_process_lock(self.config_file):
                disk_data = self._load_unsafe()
                if disk_data:
                    self._merge_disk_timestamps(disk_data)
                self._save_unsafe(self._cache)
                self._is_dirty = False


    def _merge_disk_timestamps(self, disk_data):
        # Обогащает live cache request timestamps данными другого экземпляра приложения.
        """Вспомогательный метод: объединяет таймстампы из файла с текущим кэшем."""
        self._merge_disk_timestamps_into(self._cache, disk_data)


    def _request_entry_key(self, entry):
        # Возвращает stable merge identity нового request record либо legacy numeric timestamp key.
        if isinstance(entry, dict):
            request_id = str(entry.get('id') or '').strip()
            if request_id:
                return f'id:{request_id}'
            return f'dict-ts:{entry.get("ts")!r}'
        return f'legacy-ts:{entry!r}'


    def _request_entry_timestamp(self, entry):
        # Извлекает seconds timestamp из нового request record и legacy numeric format.
        raw_value = entry.get('ts') if isinstance(entry, dict) else entry
        try:
            return float(raw_value)
        except (TypeError, ValueError):
            return None


    def _merge_disk_timestamps_into(self, target_cache, disk_data):
        # Request histories больше не мержатся через JSON: SQLite WAL является единственным runtime ledger.
        # Для backward compatibility импортируем найденные legacy records и очищаем их из target cache.
        disk_map = {str(k.get('key') or ''): k for k in (disk_data or {}).get('api_keys_with_status', []) if k.get('key')}
        for key_info in (target_cache or {}).get('api_keys_with_status', []):
            key = str(key_info.get('key') or '')
            provider = str(key_info.get('provider') or 'default')
            disk_key = disk_map.get(key) or {}
            disk_models = disk_key.get('status_by_model') or {}
            for model_id, model_status in (key_info.get('status_by_model') or {}).items():
                if not isinstance(model_status, dict):
                    continue
                own_requests = list(model_status.get('requests') or [])
                disk_requests = list((disk_models.get(model_id) or {}).get('requests') or []) if isinstance(disk_models.get(model_id), dict) else []
                if own_requests or disk_requests:
                    self._rpd_ledger.import_legacy_records(
                        key, provider=provider, model_id=str(model_id), records=[*own_requests, *disk_requests]
                    )
                model_status['requests'] = []


    def _request_save(self):
        # Помечает cache dirty и debounce-ит background persistence без file I/O в вызывающем потоке.
        """Потокобезопасно планирует сохранение настроек в фоне."""
        with self._save_state_lock:
            self._is_dirty = True
            self._save_generation += 1
        self._save_requested.emit()


    @pyqtSlot()
    def _perform_save(self):
        # Снимает короткий in-memory snapshot и запускает disk I/O в отдельном Python thread.
        """Запускает отложенное сохранение, не блокируя Qt event loop fsync/replace операциями."""
        with self._save_state_lock:
            if not self._is_dirty:
                return
            if self._save_thread and self._save_thread.is_alive():
                return
            generation = self._save_generation
        with self.file_lock:
            cache_snapshot = copy.deepcopy(self._cache)
        thread = threading.Thread(
            target=self._save_snapshot_background, args=(generation, cache_snapshot), daemon=True
        )
        with self._save_state_lock:
            self._save_thread = thread
            self._save_thread_generation = generation
        thread.start()


    def _save_snapshot_background(self, generation, cache_snapshot):
        # Мержит и сохраняет background snapshot под process-wide disk mutex и cross-process OS lock.
        error = None
        try:
            with self._disk_save_lock:
                with _settings_process_lock(self.config_file):
                    disk_data = self._load_unsafe()
                    if disk_data:
                        self._merge_disk_timestamps_into(cache_snapshot, disk_data)
                    self._save_unsafe(cache_snapshot)
        except Exception as exc:
            error = exc
        try:
            self._save_finished.emit(generation, cache_snapshot, error)
        except RuntimeError:
            pass


    @pyqtSlot(object, object, object)
    def _on_background_save_finished(self, generation, cache_snapshot, error):
        # Завершает background-save и перепланирует запись только если cache изменился за время I/O.
        with self.file_lock:
            if error is None:
                self._merge_disk_timestamps_into(self._cache, cache_snapshot)
        with self._save_state_lock:
            if self._save_thread_generation == generation:
                self._save_thread = None
                self._save_thread_generation = None
            current_generation = self._save_generation
            if error is None and generation == current_generation:
                self._is_dirty = False
            has_active_save = self._save_thread is not None and self._save_thread.is_alive()
            needs_follow_up = error is None and self._is_dirty and not has_active_save
        if error is not None:
            print(f"[SettingsManager CRITICAL] Фоновое сохранение не удалось: {error}")
        elif needs_follow_up:
            self._save_requested.emit()


    @pyqtSlot()
    def flush(self):
        # На завершении приложения дожидается background-save и синхронно фиксирует только оставшийся dirty cache.
        """Принудительно сохраняет кэш перед завершением процесса."""
        if self._save_timer.isActive():
            self._save_timer.stop()
        with self._save_state_lock:
            thread = self._save_thread
        if thread and thread.is_alive():
            thread.join()
        with self._save_state_lock:
            is_dirty = self._is_dirty
        if is_dirty:
            with self.file_lock:
                self._save_to_disk_unsafe()


    def _migrate_keys_in_cache(self):
        """[Под замком] Выполняет миграцию старого формата ключей прямо в кэше."""
        migrated = False
        key_statuses = self._cache.get('api_keys_with_status', [])
        for key_info in key_statuses:
            if 'exhausted_at' in key_info or 'requests' in key_info:
                if 'status_by_model' not in key_info: key_info['status_by_model'] = {}
                provider_id = key_info.get('provider', 'gemini')
                provider_cfg = api_config.api_providers().get(provider_id, {})
                default_model_id = next(iter(provider_cfg.get('models', {}).values()), {}).get('id')
                if default_model_id and default_model_id not in key_info['status_by_model']:
                    key_info['status_by_model'][default_model_id] = {
                        "exhausted_at": key_info.pop('exhausted_at', None),
                        "exhausted_level": key_info.pop('exhausted_level', 0),
                        "requests": key_info.pop('requests', [])
                    }
                    migrated = True
        if not key_statuses and 'api_keys' in self._cache:
            old_keys = self._cache.pop('api_keys', [])
            self._cache['api_keys_with_status'] = [{"key": key, "provider": "gemini", "status_by_model": {}} for key in old_keys]
            migrated = True
        if migrated:
            print("[SettingsManager] Обнаружен и мигрирован старый формат хранения ключей.")
            self._save_to_disk_unsafe()


    def load_settings(self):
        with self.file_lock:
            return self._cache.copy()


    def save_settings(self, settings_dict):
        # Обновляет полный settings cache и отдает persistence debounce/background saver.
        with self.file_lock:
            self._cache = settings_dict
            self._request_save()
        return True


    @pyqtSlot(dict)
    def on_event(self, event_data: dict):
        event_name = event_data.get('event')
        data = event_data.get('data', {})
        if event_name == 'fatal_error':
            payload = data.get('payload', {})
            if payload.get('type') == 'quota_exceeded':
                source = event_data.get('source', '')
                if source.startswith('worker_'):
                    key = event_data.get('worker_key', '')
                    model_id = payload.get('model_id') 
                    if key and model_id:
                        self.mark_key_as_exhausted(key, model_id)


    def ensure_config_dir(self):
        if not os.path.exists(self.config_dir):
            os.makedirs(self.config_dir, exist_ok=True)

