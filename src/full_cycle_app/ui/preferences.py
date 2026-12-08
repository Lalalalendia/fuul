from __future__ import annotations

import atexit
import json
import threading
from pathlib import Path
from typing import Any

from full_cycle_app.config.paths import app_data_dir


class UiPreferences:
    """Small durable JSON store for user-facing UI choices.

    Preferences are intentionally separate from project/business data: they are
    workstation-local defaults such as remembered checkboxes and filters.
    """

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path is not None else app_data_dir() / "ui_preferences.json"
        self._lock = threading.RLock()
        self._loaded = False
        self._values: dict[str, Any] = {}
        self._save_delay_sec = 0.35
        self._save_timer: threading.Timer | None = None
        self._dirty = False

    def _ensure_loaded(self) -> None:
        with self._lock:
            if self._loaded:
                return
            self._loaded = True
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError, TypeError):
                raw = {}
            self._values = dict(raw) if isinstance(raw, dict) else {}

    def has(self, key: str) -> bool:
        self._ensure_loaded()
        with self._lock:
            return str(key) in self._values

    def get(self, key: str, default: Any = None) -> Any:
        self._ensure_loaded()
        with self._lock:
            return self._values.get(str(key), default)

    def get_bool(self, key: str, default: bool = False) -> bool:
        value = self.get(key, default)
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return bool(value)
        text = str(value or "").strip().casefold()
        if text in {"1", "true", "yes", "on"}:
            return True
        if text in {"0", "false", "no", "off", ""}:
            return False
        return bool(default)

    def get_int(self, key: str, default: int = 0) -> int:
        try:
            return int(self.get(key, default))
        except (TypeError, ValueError):
            return int(default)

    def get_float(self, key: str, default: float = 0.0) -> float:
        try:
            return float(self.get(key, default))
        except (TypeError, ValueError):
            return float(default)

    def get_int_set(self, key: str) -> set[int]:
        raw = self.get(key, [])
        if not isinstance(raw, (list, tuple, set)):
            return set()
        out: set[int] = set()
        for value in raw:
            try:
                number = int(value)
            except (TypeError, ValueError):
                continue
            if number > 0:
                out.add(number)
        return out

    def set(self, key: str, value: Any) -> None:
        self.update({str(key): value})

    def update(self, values: dict[str, Any]) -> None:
        if not values:
            return
        self._ensure_loaded()
        with self._lock:
            self._values.update({str(key): value for key, value in values.items()})
            self._dirty = True
            self._schedule_save_locked()

    def _schedule_save_locked(self) -> None:
        # Debounce bursts from sliders/checkboxes/combo boxes into one atomic rewrite.
        timer = self._save_timer
        if timer is not None:
            return
        timer = threading.Timer(self._save_delay_sec, self.flush)
        timer.daemon = True
        self._save_timer = timer
        timer.start()

    def flush(self) -> None:
        # Persist pending UI choices immediately; called at process exit as a last safety net.
        self._ensure_loaded()
        with self._lock:
            timer = self._save_timer
            self._save_timer = None
            if timer is not None and timer is not threading.current_thread():
                timer.cancel()
            if not self._dirty:
                return
            self._save_locked()
            self._dirty = False

    def _save_locked(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(self.path.suffix + ".tmp")
            tmp.write_text(
                json.dumps(self._values, ensure_ascii=False, indent=2, sort_keys=True),
                encoding="utf-8",
            )
            tmp.replace(self.path)
        except OSError:
            # UI preferences must never prevent the application from working.
            pass


ui_preferences = UiPreferences()
atexit.register(ui_preferences.flush)
