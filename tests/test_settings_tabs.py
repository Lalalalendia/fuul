from pathlib import Path


def test_settings_dialog_has_requested_tabs() -> None:
    # Проверяет объединение профиля, бэкапов и парсеров в одном окне настроек.
    source = Path("src/full_cycle_app/ui/settings.py").read_text(encoding="utf-8")

    assert 'self.tabs.addTab(self.profile_page, "Профиль")' in source
    assert 'self.tabs.addTab(self.backups_page, "Бэкапы")' in source
    assert 'self.tabs.addTab(self.parser_profiles_page, "Профили парсера")' in source
    assert 'self.tabs.addTab(self.api_keys_page, "API-ключи")' in source
    assert 'GeminiApiKeysSettingsWidget(' in source
    assert 'PerformanceDiagnosticsDialog(' in source
    assert 'DatabaseBackupsDialog(' in source
    assert 'ParserProfilesDialog(' in source


def test_embedded_pages_hide_their_own_close_controls() -> None:
    # Проверяет, что внутри общего окна вкладки не пытаются закрывать сами себя.
    backups = Path("src/full_cycle_app/storage/ui/backups.py").read_text(encoding="utf-8")
    parser = Path("src/full_cycle_app/sources/ui/parser_profiles.py").read_text(encoding="utf-8")
    performance = Path("src/full_cycle_app/ui/performance.py").read_text(encoding="utf-8")

    assert 'embedded: bool = False' in backups
    assert 'if not self._embedded:' in backups
    assert 'embedded: bool = False' in parser
    assert 'if not self._embedded:' in parser
    assert 'embedded: bool = False' in performance


def test_main_settings_uses_shared_gemini_settings_manager() -> None:
    source = Path("src/full_cycle_app/ui/main_window/shell.py").read_text(encoding="utf-8")
    method = source.split("def _open_settings", 1)[1].split("def _open_parser_profiles", 1)[0]
    assert "self._gemini_runtime.ensure_settings_started()" in method
    assert "return self._gemini_runtime.settings_manager" in method
    assert "settings_manager_provider=provide_settings_manager" in method


def test_settings_only_runtime_does_not_start_translation_engine() -> None:
    source = Path("src/full_cycle_app/translation/runtime.py").read_text(encoding="utf-8")
    settings_only = source.split("def ensure_settings_started", 1)[1].split("def ensure_started", 1)[0]
    assert "SettingsManager(" in settings_only
    assert "QThread(" not in settings_only
    assert "TranslationEngine(" not in settings_only
    assert "ChapterQueueManager(" not in settings_only
