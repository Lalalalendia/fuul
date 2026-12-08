from source_contracts import read_feature_source
from pathlib import Path


MAIN_WINDOW = Path("src/full_cycle_app/ui/main_window/window.py")
PROJECT_DIALOGS = Path("src/full_cycle_app/projects/ui/dialogs.py")


def test_translation_actions_live_inside_project_card() -> None:
    # Защищает требование: translator управляется из карточки проекта, а не из общего toolbar.
    dialogs = read_feature_source(PROJECT_DIALOGS)
    main = read_feature_source(MAIN_WINDOW)
    toolbar = main.split("toolbar = QHBoxLayout()", 1)[1].split("self.projects_table =", 1)[0]
    assert "▶ Перевести выбранные" in dialogs
    assert 'QPushButton("Стоп перевод")' in dialogs
    assert "Перевести выбранные" not in toolbar
    assert "Стоп перевод" not in toolbar


def test_toc_displays_source_and_translation_state_separately() -> None:
    # Проверяет, что source cache и русский перевод видны как два разных состояния одной главы.
    dialogs = read_feature_source(PROJECT_DIALOGS)
    assert '["#", "Глава", "Источник", "Симв.", "Перевод", "Рус. симв.", "Выкладка", "URL"]' in dialogs
    assert '"translated": "Переведена"' in dialogs
    assert '"edited": "Отредактирована"' in dialogs
    assert '"stale": "Устарела"' in dialogs


def test_translation_settings_use_donor_style_available_and_active_key_pools() -> None:
    # Защищает двухпанельный key UI: persistent pool слева и явный session selection справа.
    settings = read_feature_source(Path("src/full_cycle_app/translation/ui/settings.py"))
    assert 'QGroupBox(f"2. Доступные ключи ({provider_name})")' in settings
    assert 'QGroupBox("3. Активные ключи для сессии")' in settings
    assert 'QPushButton(">>")' in settings
    assert 'QPushButton("<<")' in settings
    assert 'QPushButton("\'Отбелить\'…")' in settings
    assert 'QPushButton("\'Покрасить\'…")' in settings
    assert '"api_keys": self.key_pool.active_keys()' in settings
    assert 'Попыток: {used}/{limit}' in settings


def test_translation_settings_follow_compact_old_gemini_layout() -> None:
    # Защищает компактную геометрию: key pool растягивается, параметры сгруппированы, prompt вынесен во вкладку.
    settings = read_feature_source(Path("src/full_cycle_app/translation/ui/settings.py"))
    assert "self.setMinimumSize(760, 600)" in settings
    assert "self.resize(1020, 700)" in settings
    assert 'QGroupBox("Сессия")' in settings
    assert 'QGroupBox("Обработка")' in settings
    assert 'QGroupBox("Дополнительно")' in settings
    assert 'tabs.addTab(settings_tab, "Настройки")' in settings
    assert 'tabs.addTab(prompts_tab, "Промпт")' in settings
    assert "int(available.height() * 0.75)" in settings
    assert "settings_layout.addWidget(self.key_pool, 1)" in settings


def test_global_api_key_settings_support_bulk_paste_and_persistent_pool() -> None:
    settings = read_feature_source(Path("src/full_cycle_app/translation/ui/settings.py"))
    assert "class GeminiApiKeysSettingsWidget" in settings
    assert 'QGroupBox("Массовое добавление")' in settings
    assert 'QPushButton("Вставить из буфера")' in settings
    assert 'QPushButton("Добавить в пул")' in settings
    assert "settings_manager.add_keys_atomically" in settings
    assert 'QPushButton("\'Отбелить\' выбранные")' in settings
