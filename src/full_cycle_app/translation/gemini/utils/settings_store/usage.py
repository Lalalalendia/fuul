from __future__ import annotations

from .timezone_support import PYTZ_AVAILABLE
from datetime import datetime
from .timezone_support import pytz
import time
from datetime import timedelta
from datetime import timezone


class UsageOperations:
    def get_request_count(self, key_info, model_id):
        # Считает фактически начатые provider requests в активном reset window.
        return self._get_request_count_for_key_info(key_info, model_id)


    def get_remaining_request_budget(self, key_to_find, model_id, rpd_limit):
        # Возвращает остаток RPD для ключа/модели либо None, когда локальный daily limit не задан.
        try:
            limit = int(rpd_limit or 0)
        except (TypeError, ValueError):
            return None
        if limit <= 0 or not key_to_find or not model_id:
            return None
        key_info = self.get_key_info(key_to_find)
        if not key_info:
            return None
        return max(0, limit - self.get_request_count(key_info, model_id))


    def get_remaining_request_budget_snapshot(self, keys, model_id, rpd_limit):
        # Читает compact RPD budgets из immutable published snapshot без deepcopy request histories и disk/file lock.
        try:
            limit = int(rpd_limit or 0)
        except (TypeError, ValueError):
            return None
        normalized_keys = list(dict.fromkeys(str(key) for key in (keys or ()) if key))
        if limit <= 0 or not model_id:
            return None
        with self._rpd_snapshot_lock:
            by_key = self._rpd_key_snapshot
            if any(key not in by_key for key in normalized_keys):
                return None
            selected = {key: by_key[key] for key in normalized_keys}
        return {
            key: max(0, limit - self._get_request_count_for_snapshot_key_info(selected[key], model_id))
            for key in normalized_keys
        }


    def _get_request_count_for_snapshot_key_info(self, key_info, model_id):
        # Snapshot содержит уже вычисленные counts и не обращается к disk/ledger на scheduler hot path.
        if key_info.get('shared_request_counter'):
            return int(key_info.get('shared_count') or 0)
        return int((key_info.get('counts_by_model') or {}).get(str(model_id), 0) or 0)


    def get_request_timestamps(self, key_info, model_id):
        # Возвращает durable provider-start timestamps из SQLite ledger.
        if not model_id or not key_info:
            return []
        return self._rpd_ledger.get_timestamps(str(key_info.get('key') or ''), str(model_id))


    def _count_valid_requests_in_window(self, timestamps, policy):
        # Считает valid starts по timestamp части backward-compatible request records.
        if not timestamps:
            return 0
        now = time.time()
        normalized = [timestamp for entry in timestamps if (timestamp := self._request_entry_timestamp(entry)) is not None]
        if policy['type'] == 'rolling':
            cutoff = now - (policy['duration_hours'] * 3600)
            return len([timestamp for timestamp in normalized if timestamp > cutoff])
        elif policy['type'] == 'daily' and PYTZ_AVAILABLE:
            try:
                tz = pytz.timezone(policy["timezone"])
                now_in_tz = datetime.now(timezone.utc).astimezone(tz)
                last_reset = now_in_tz.replace(hour=policy.get("reset_hour", 0), minute=policy.get("reset_minute", 1), second=0, microsecond=0)
                if last_reset > now_in_tz:
                    last_reset -= timedelta(days=1)
                last_reset_ts = last_reset.timestamp()
                return len([timestamp for timestamp in normalized if timestamp > last_reset_ts])
            except Exception:
                cutoff = now - (24 * 3600)
                return len([timestamp for timestamp in normalized if timestamp > cutoff])
        cutoff = now - (24 * 3600)
        return len([timestamp for timestamp in normalized if timestamp > cutoff])

