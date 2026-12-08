from source_contracts import read_feature_source
from pathlib import Path


PROJECT_DIALOGS = Path("src/full_cycle_app/projects/ui/dialogs.py")
TASKS_WIDGET = Path("src/full_cycle_app/translation/ui/tasks.py")
MAIN_WINDOW = Path("src/full_cycle_app/ui/main_window/window.py")
CONTROLLER = Path("src/full_cycle_app/translation/controller.py")


def test_project_card_has_project_and_tasks_tabs() -> None:
    # Защищает требование: текущий project workspace остаётся на первой вкладке, Gemini queue живёт на второй.
    dialogs = read_feature_source(PROJECT_DIALOGS)
    assert "self.tabs = QTabWidget()" in dialogs
    assert 'self.tabs.addTab(project_tab, "Проект")' in dialogs
    assert 'self.tabs.addTab(self.translation_tasks, "Задачи")' in dialogs
    assert "self.translation_tasks = TranslationTasksWidget(self)" in dialogs


def test_tasks_tab_keeps_gemini_filters_and_progress() -> None:
    # Проверяет фильтры очереди и отдельный progress текущей Gemini-фазы независимо от способа отображения задач.
    text = read_feature_source(TASKS_WIDGET)
    assert '"Все задачи"' in text
    assert '"Глоссарий"' in text
    assert '"Перевод"' in text
    assert "self.progress = QProgressBar()" in text
    assert '"glossary_batch_task"' in text
    assert '"epub_batch"' in text
    assert '"epub_chunk"' in text


def test_controller_streams_donor_task_queue_to_project_card() -> None:
    # Защищает live progress contract: task_state_changed читается из cache и отправляется в карточку без SQLite query из UI.
    controller = read_feature_source(CONTROLLER)
    main = read_feature_source(MAIN_WINDOW)
    assert "tasks_changed = QtCore.pyqtSignal(object)" in controller
    assert 'if event_name == "task_state_changed":' in controller
    assert "self.tasks_changed.emit(self.current_task_snapshot())" in controller
    assert "get_ui_state_list()" in controller
    assert "controller.tasks_changed.connect(self._on_translation_tasks_changed)" in main
    assert "card.set_translation_tasks(snapshot)" in main
