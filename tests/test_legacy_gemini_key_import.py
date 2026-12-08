import json
from pathlib import Path

from full_cycle_app.translation.legacy_keys import legacy_gemini_settings_path, read_legacy_gemini_keys


def test_legacy_gemini_settings_path_matches_old_application_contract(tmp_path: Path) -> None:
    # Проверяет фиксированный ~/.epub_translator/settings.json путь старой Gemini.
    assert legacy_gemini_settings_path(tmp_path) == tmp_path / ".epub_translator" / "settings.json"


def test_old_key_reader_supports_status_and_legacy_formats_without_other_providers(tmp_path: Path) -> None:
    # Проверяет сбор Gemini keys из обоих старых форматов с дедупликацией и без OpenRouter keys.
    path = legacy_gemini_settings_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({
        "api_keys_with_status": [
            {"key": "gemini-A", "provider": "gemini", "status_by_model": {"x": {"exhausted_level": 2}}},
            {"key": "other-provider", "provider": "openrouter", "status_by_model": {}},
            {"key": "gemini-B", "status_by_model": {}},
        ],
        "api_keys": ["gemini-B", "gemini-C"],
    }), encoding="utf-8")

    assert read_legacy_gemini_keys(path) == ["gemini-A", "gemini-B"]


def test_old_key_reader_falls_back_to_plain_api_keys_list(tmp_path: Path) -> None:
    # Проверяет legacy api_keys только когда нового api_keys_with_status пула нет.
    path = legacy_gemini_settings_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"api_keys": ["gemini-A", "gemini-A", "gemini-C"]}), encoding="utf-8")

    assert read_legacy_gemini_keys(path) == ["gemini-A", "gemini-C"]


class _FakeSettingsManager:
    def __init__(self, existing: set[str] | None = None):
        # Хранит минимальный key pool для проверки import contract без PyQt runtime.
        self.keys = set(existing or set())

    def add_keys_atomically(self, new_keys: set, provider_id: str) -> int:
        # Добавляет только отсутствующие Gemini keys и возвращает число новых записей.
        assert provider_id == "gemini"
        before = len(self.keys)
        self.keys.update(new_keys)
        return len(self.keys) - before


def test_legacy_key_import_adds_only_missing_keys(tmp_path: Path) -> None:
    # Проверяет автоматический import в текущий pool без старых quota/status данных.
    from full_cycle_app.translation.legacy_keys import import_legacy_gemini_keys

    path = legacy_gemini_settings_path(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({
        "api_keys_with_status": [
            {"key": "gemini-A", "provider": "gemini", "status_by_model": {"model": {"exhausted_level": 2}}},
            {"key": "gemini-B", "provider": "gemini", "status_by_model": {}},
        ],
    }), encoding="utf-8")
    manager = _FakeSettingsManager({"gemini-A"})

    result = import_legacy_gemini_keys(manager, home=tmp_path)

    assert result["found"] == 2
    assert result["added"] == 1
    assert manager.keys == {"gemini-A", "gemini-B"}
