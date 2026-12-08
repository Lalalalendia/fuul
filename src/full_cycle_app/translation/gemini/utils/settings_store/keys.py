from __future__ import annotations

from full_cycle_app.translation.api_keys import filter_valid_api_keys, is_valid_gemini_api_key

from .timezone_support import PYTZ_AVAILABLE
from ...api import config as api_config
from datetime import datetime
from .timezone_support import pytz
import time
from datetime import timedelta
from datetime import timezone


class KeysOperations:
    def _get_status_for_model(self, key_info, model_id):
        if 'status_by_model' not in key_info:
            key_info['status_by_model'] = {}
        if model_id not in key_info['status_by_model']:
            key_info['status_by_model'][model_id] = {"exhausted_at": None, "exhausted_level": 0, "requests": []}
        return key_info['status_by_model'][model_id]


    def is_key_limit_active(self, key_info, model_id):
        if not model_id: return False
        model_status = self._get_status_for_model(key_info, model_id)
        timestamp = model_status.get("exhausted_at")
        level = model_status.get("exhausted_level", 0)
        if not timestamp or level < 2: return False
        provider = key_info.get("provider", "default")
        policy = api_config.api_providers().get(provider, {}).get('reset_policy', api_config.default_reset_policy())
        exhausted_time_utc = datetime.fromtimestamp(timestamp, tz=timezone.utc)
        now_utc = datetime.now(timezone.utc)
        if policy["type"] == "rolling":
            return now_utc < exhausted_time_utc + timedelta(hours=policy["duration_hours"])
        elif policy["type"] == "daily" and PYTZ_AVAILABLE:
            try:
                tz = pytz.timezone(policy["timezone"])
                now_in_tz = now_utc.astimezone(tz)
                last_reset = now_in_tz.replace(hour=policy.get("reset_hour",0), minute=policy.get("reset_minute",1), second=0, microsecond=0)
                if last_reset > now_in_tz: last_reset -= timedelta(days=1)
                return exhausted_time_utc.astimezone(tz) > last_reset
            except Exception: return now_utc < exhausted_time_utc + timedelta(hours=24)
        else: return now_utc < exhausted_time_utc + timedelta(hours=24)


    def get_key_info(self, key_to_find):
        with self.file_lock:
            for key_info in self._cache.get('api_keys_with_status', []):
                if key_info['key'] == key_to_find:
                    return key_info.copy()
        return None


    def get_key_auth_status(self, key_info):
        # Возвращает persistent auth-state ключа. Legacy записи считаются еще не проверенными.
        raw = key_info.get("auth_status") if isinstance(key_info, dict) else None
        if not isinstance(raw, dict):
            return {"state": "unverified", "reason": "", "http_status": None, "updated_at": None}
        state = str(raw.get("state") or "unverified").strip().lower()
        if state not in {"unverified", "verified", "rejected"}:
            state = "unverified"
        return {
            "state": state,
            "reason": str(raw.get("reason") or ""),
            "http_status": raw.get("http_status"),
            "updated_at": raw.get("updated_at"),
        }


    def is_key_auth_usable(self, key_info):
        # Structural validity checks live outside the store; this gate only blocks provider-rejected credentials.
        return self.get_key_auth_status(key_info).get("state") != "rejected"


    def mark_key_auth_status(self, key_to_update, state, *, reason="", http_status=None):
        # Persists provider authentication evidence without confusing it with model quota exhaustion.
        state = str(state or "unverified").strip().lower()
        if state not in {"unverified", "verified", "rejected"}:
            state = "unverified"
        changed = False
        with self.file_lock:
            for key_info in self._cache.get('api_keys_with_status', []):
                if key_info.get('key') != key_to_update:
                    continue
                new_status = {
                    "state": state,
                    "reason": str(reason or "")[:1000],
                    "http_status": int(http_status) if http_status is not None else None,
                    "updated_at": time.time(),
                }
                old = key_info.get("auth_status") if isinstance(key_info.get("auth_status"), dict) else {}
                comparable_old = {k: old.get(k) for k in ("state", "reason", "http_status")}
                comparable_new = {k: new_status.get(k) for k in ("state", "reason", "http_status")}
                if comparable_old != comparable_new:
                    key_info["auth_status"] = new_status
                    changed = True
                break
            if changed:
                self._request_save()
        if changed:
            self._post_event('key_statuses_updated')
        return changed


    def clear_key_auth_status(self, key_to_clear):
        # Manual reset makes a previously rejected credential eligible for one more real provider check.
        return self.mark_key_auth_status(key_to_clear, "unverified", reason="manual_reset", http_status=None)


    def get_key_reset_time_str(self, key_info, model_id):
        if not model_id: return "Модель не выбрана"
        model_status = self._get_status_for_model(key_info, model_id)
        timestamp = model_status.get("exhausted_at")
        if not timestamp: return "Активен"
        provider = key_info.get("provider", "default")
        policy = api_config.api_providers().get(provider, {}).get('reset_policy', api_config.default_reset_policy())
        exhausted_time_utc = datetime.fromtimestamp(timestamp, tz=timezone.utc)
        reset_time_utc = None
        if policy["type"] == "rolling":
            reset_time_utc = exhausted_time_utc + timedelta(hours=policy["duration_hours"])
        elif policy["type"] == "daily" and PYTZ_AVAILABLE:
            try:
                tz = pytz.timezone(policy["timezone"])
                now_in_tz = datetime.now(tz)
                next_reset_in_tz = now_in_tz.replace(hour=policy.get("reset_hour", 0), minute=policy.get("reset_minute", 1), second=0, microsecond=0)
                if next_reset_in_tz <= now_in_tz: next_reset_in_tz += timedelta(days=1)
                reset_time_utc = next_reset_in_tz.astimezone(timezone.utc)
            except Exception as e:
                print(f"[ERROR] Ошибка расчета времени для ключа (daily policy): {e}")
                reset_time_utc = exhausted_time_utc + timedelta(hours=24)
        else:
            reset_time_utc = exhausted_time_utc + timedelta(hours=24)
        if reset_time_utc:
            local_reset_time = reset_time_utc.astimezone()
            return f"Сброс ~{local_reset_time.strftime('%H:%M (%d.%m)')}"
        return "Сброс в течение 24ч"


    def _get_request_count_for_key_info(self, key_info, model_id):
        # RPD usage читается из SQLite ledger; JSON хранит только конфигурацию/exhaustion metadata.
        return self._ledger_request_count(key_info, model_id)


    def try_consume_request_budget(self, key_to_update, model_id, rpd_limit, required=1):
        # Атомарно фиксирует provider start в SQLite WAL без чтения/перезаписи settings.json.
        if not key_to_update or not model_id:
            return False, 0, 0
        try:
            limit = max(0, int(rpd_limit or 0))
        except (TypeError, ValueError):
            limit = 0
        try:
            required = max(1, int(required or 1))
        except (TypeError, ValueError):
            required = 1
        with self.file_lock:
            key_info = next(
                (item for item in self._cache.get('api_keys_with_status', []) if item.get('key') == key_to_update),
                None,
            )
            if key_info is None:
                return False, 0 if limit > 0 else None, 0 if limit > 0 else None
            provider_id, _, policy, shared, provider_model_ids = self._provider_budget_spec(key_info, model_id)
        allowed, remaining_before, remaining_after, new_count = self._rpd_ledger.try_consume(
            str(key_to_update),
            model_id=str(model_id),
            provider=provider_id,
            since=self._request_window_start(policy),
            limit=limit,
            required=required,
            shared_request_counter=shared,
            provider_model_ids=provider_model_ids,
        )
        if not allowed:
            return False, remaining_before, remaining_after
        self._update_rpd_snapshot_after_consume(key_to_update, model_id, new_count)
        self._post_event('request_count_updated', {'key': key_to_update, 'model_id': model_id, 'count': new_count})
        return True, remaining_before, remaining_after


    def increment_request_count(self, key_to_update, model_id):
        # Учитывает один provider start без RPD ceiling для legacy callers через тот же атомарный путь.
        allowed, _, _ = self.try_consume_request_budget(key_to_update, model_id, 0, required=1)
        return allowed


    def decrement_request_count(self, key_to_update, model_id):
        # Запрещает blind rollback уже допущенного provider slot; pre-provider permits возвращаются scheduler-ом до RPD commit.
        return False


    def load_key_statuses(self):
        # Возвращает key statuses и сохраняет автоматический reset лимитов без disk I/O в GUI-потоке.
        with self.file_lock:
            if self._check_and_reset_limits_in_cache():
                self._publish_rpd_snapshot_unsafe()
                self._request_save()
            return self._cache.get('api_keys_with_status', []).copy()


    def save_key_statuses(self, key_statuses):
        # Обновляет key statuses в памяти и планирует crash-safe background save.
        with self.file_lock:
            self._cache['api_keys_with_status'] = key_statuses
            if 'api_keys' in self._cache:
                del self._cache['api_keys']
            self._publish_rpd_snapshot_unsafe()
            self._request_save()
        self._post_event('key_statuses_updated')
        return True


    def remove_keys_atomically(self, keys_to_remove: set):
        # Удаляет keys из cache и откладывает persistence без блокировки UI.
        removed_count = -1
        with self.file_lock: 
            key_statuses = self._cache.get('api_keys_with_status', [])
            initial_count = len(key_statuses)
            updated_statuses = [ki for ki in key_statuses if ki['key'] not in keys_to_remove]
            removed_count = initial_count - len(updated_statuses)
            if removed_count > 0:
                self._cache['api_keys_with_status'] = updated_statuses
                self._publish_rpd_snapshot_unsafe()
                self._request_save()
        if removed_count > 0:
            self._post_event('key_statuses_updated')
        return removed_count


    def mark_key_as_exhausted(self, key_to_mark, model_id):
        """
        [Потокобезопасно] Помечает ключ как исчерпанный для конкретной модели.
        Адаптировано для работы с in-memory кэшем.
        """
        if not model_id: return False
        updated = False
        with self.file_lock:
            # Итерируемся прямо по списку в кэше
            for key_info in self._cache.get('api_keys_with_status', []):
                if key_info['key'] == key_to_mark:
                    model_status = self._get_status_for_model(key_info, model_id)
                    model_status['exhausted_at'] = time.time()
                    model_status['exhausted_level'] = 2
                    updated = True
                    break
            if updated:
                # Используем механизм отложенного сохранения, чтобы не фризить GUI при ошибке
                self._publish_rpd_snapshot_unsafe()
                self._request_save()
        # Уведомление отправляем вне блокировки
        if updated:
            self._post_event('key_statuses_updated')
        return updated


    def add_keys_atomically(self, new_keys: set, provider_id: str):
        # Валидирует вход на storage boundary: мусор не должен попасть в settings даже вне GUI.
        clean_keys = filter_valid_api_keys(new_keys, provider_id)
        added_count = -1
        with self.file_lock:
            key_statuses = self._cache.get('api_keys_with_status', [])
            existing_keys = {ki['key'] for ki in key_statuses}
            added_count_internal = 0
            for key in clean_keys:
                if key not in existing_keys:
                    key_statuses.append({"key": key, "provider": provider_id, "status_by_model": {}, "auth_status": {"state": "unverified", "reason": "", "http_status": None, "updated_at": None}})
                    added_count_internal += 1
            if added_count_internal > 0:
                self._cache['api_keys_with_status'] = key_statuses
                self._publish_rpd_snapshot_unsafe()
                self._request_save()
                added_count = added_count_internal
            else:
                added_count = 0
        if added_count > 0:
            self._post_event('key_statuses_updated')
        return added_count


    def get_api_keys(self):
        # Старые мусорные записи могут остаться в settings для ручного удаления, но runtime их не получает.
        with self.file_lock:
            return [
                item['key']
                for item in self._cache.get('api_keys_with_status', [])
                if str(item.get('provider') or 'gemini').lower() != 'gemini'
                or (is_valid_gemini_api_key(item.get('key')) and self.is_key_auth_usable(item))
            ]


    def save_api_keys(self, keys_list):
        clean_keys = filter_valid_api_keys(keys_list, "gemini")
        key_statuses = [{"key": key, "provider": "gemini", "status_by_model": {}, "auth_status": {"state": "unverified", "reason": "", "http_status": None, "updated_at": None}} for key in clean_keys]
        return self.save_key_statuses(key_statuses)

