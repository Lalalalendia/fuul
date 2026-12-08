from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from full_cycle_app.translation.gemini.utils.settings import SettingsManager


def legacy_gemini_settings_path(home: str | Path | None = None) -> Path:
    # Возвращает фиксированный settings.json, который использовало старое приложение Gemini.
    base = Path(home).expanduser() if home is not None else Path.home()
    return base / ".epub_translator" / "settings.json"


def read_legacy_gemini_keys(path: str | Path) -> list[str]:
    # Читает Gemini keys из нового и legacy форматов старого SettingsManager без переноса runtime-статусов.
    source = Path(path)
    if not source.is_file():
        return []
    try:
        payload = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return []
    if not isinstance(payload, dict):
        return []

    keys: list[str] = []
    statuses = payload.get("api_keys_with_status")
    if isinstance(statuses, list):
        for item in statuses:
            if not isinstance(item, dict):
                continue
            if str(item.get("provider") or "gemini").strip().lower() != "gemini":
                continue
            key = str(item.get("key") or "").strip()
            if key:
                keys.append(key)
    if not keys:
        legacy = payload.get("api_keys")
        if isinstance(legacy, list):
            keys.extend(str(value or "").strip() for value in legacy if str(value or "").strip())
    return list(dict.fromkeys(keys))


def import_legacy_gemini_keys(
    settings_manager: "SettingsManager",
    *,
    home: str | Path | None = None,
    current_config_path: str | Path | None = None,
) -> dict[str, object]:
    # Импортирует отсутствующие старые Gemini keys в текущий пул, сохраняя новые RPD/status отдельно.
    source = legacy_gemini_settings_path(home)
    try:
        if current_config_path is not None and source.resolve() == Path(current_config_path).resolve():
            return {"path": str(source), "found": 0, "added": 0, "skipped_current": True}
    except OSError:
        pass
    keys = read_legacy_gemini_keys(source)
    if not keys:
        return {"path": str(source), "found": 0, "added": 0, "skipped_current": False}
    added = int(settings_manager.add_keys_atomically(set(keys), "gemini") or 0)
    return {"path": str(source), "found": len(keys), "added": added, "skipped_current": False}
