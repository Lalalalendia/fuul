from source_contracts import read_feature_source
from pathlib import Path


def test_main_window_exposes_unified_settings_gear() -> None:
    # Проверяет единственную шестерёнку общих сервисных настроек на главной панели.
    source = read_feature_source(Path("src/full_cycle_app/ui/main_window/window.py"))

    assert 'self.settings_button = QPushButton("⚙")' in source
    assert 'self.settings_button.clicked.connect(self._open_settings)' in source
    assert 'self.db_backups_button = QPushButton' not in source
    assert 'self.performance_button = QPushButton' not in source
    assert 'self.parser_profiles_button = QPushButton' not in source


def test_parser_profiles_dialog_exposes_full_typical_site_contract() -> None:
    # Проверяет UI-поля URL, TOC и chapter selectors без зависимости теста от установленного Qt runtime.
    source = read_feature_source(Path("src/full_cycle_app/sources/ui/parser_profiles.py"))

    for field in (
        "book_id_regex_edit",
        "book_url_edit",
        "toc_url_edit",
        "book_wait_edit",
        "toc_wait_edit",
        "toc_links_edit",
        "toc_expand_edit",
        "title_css_edit",
        "content_css_edit",
        "next_css_edit",
        "remove_css_edit",
    ):
        assert f"self.{field}" in source


def test_parser_profiles_dialog_exposes_global_special_chapter_title_rules() -> None:
    # Проверяет редактируемые двуязычные маркеры и скобки в общей шестерёнке парсеров.
    source = read_feature_source(Path("src/full_cycle_app/sources/ui/parser_profiles.py"))

    assert 'QGroupBox("Особые названия глав — глобальные правила")' in source
    assert "title_rules_enabled_check" in source
    assert "title_brackets_edit" in source
    assert "title_rule_edits" in source
    assert "save_settings(self._profiles, self._title_rules)" in source
