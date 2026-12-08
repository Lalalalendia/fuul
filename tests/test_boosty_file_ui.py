from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QDialog, QMessageBox

from full_cycle_app.storage.store import ProjectStore


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def data(tmp_path, app, monkeypatch):
    import full_cycle_app.ui
    from full_cycle_app.boosty.ui import BoostyPlannerWindow
    store = ProjectStore(tmp_path / "data/projects.sqlite3")
    account = store.add_account(login="rulate", site_user_id=1)
    project = store.add_project(account_id=account, rulate_book_id=100,
        rulate_url="https://tl.rulate.ru/book/100", title_ru="Книга из файла")
    boosty = store.ensure_boosty_account(creator_slug="ranobemen", profile_dir=tmp_path / "boosty")
    store.replace_boosty_subscription_levels(account_id=boosty["id"], levels=[{"name": "Тест", "price_text": "100"}])
    warnings = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: warnings.append(str(args[-1])) or QMessageBox.StandardButton.Ok)
    window = BoostyPlannerWindow(project_store=store, selected_project_id=project)
    monkeypatch.setattr(window.controller, "ensure_account", lambda slug: boosty)
    yield store, project, window, warnings
    window.close()
    store.close()


def test_import_ready_files_and_build_queue_through_real_qt_buttons(data, app, monkeypatch, tmp_path):
    from full_cycle_app.boosty import file_import
    store, project, window, warnings = data
    paths = []
    for index in (1, 2):
        path = tmp_path / f"Глава {index}.txt"
        path.write_text(f"Глава {index}\nГотовый русский текст {index}.", encoding="utf-8")
        paths.append(str(path))
    monkeypatch.setattr(file_import.QFileDialog, "getOpenFileNames", lambda *args: (paths, ""))
    def accept_preview(dialog):
        dialog.accept()
        return dialog.result()
    monkeypatch.setattr(file_import.TranslationImportPreviewDialog, "exec", accept_preview)
    window.show()
    app.processEvents()
    QTest.mouseClick(window.file_import_button, Qt.MouseButton.LeftButton)
    assert not warnings
    assert "Готовые главы загружены: 2" in window.log.toPlainText()
    source = store.get_boosty_project_source(project)
    assert source is not None and source["domain"] == "file"
    window.access_mode.setCurrentIndex(window.access_mode.findData("public"))
    QTest.mouseClick(window.preview_button, Qt.MouseButton.LeftButton)
    assert not warnings
    queue = store.list_boosty_posts(project_id=project)
    assert len(queue) == 1 and queue[0]["status"] == "ready"
    assert queue[0]["first_chapter_index"] == 1 and queue[0]["last_chapter_index"] == 2
    assert "Готовый русский текст 1." in queue[0]["body_text"]
    assert "Готовый русский текст 2." in queue[0]["body_text"]
    assert queue[0]["body_text"].count("Глава 1") == 1
    assert store._conn.execute("PRAGMA foreign_key_check").fetchall() == []
    window._set_busy(True)
    assert not window.file_import_button.isEnabled()
    window._set_busy(False)


def test_cancelled_file_import_creates_no_source_or_queue(data, app, monkeypatch, tmp_path):
    from full_cycle_app.boosty import file_import
    store, project, window, warnings = data
    monkeypatch.setattr(file_import.QFileDialog, "getOpenFileNames", lambda *args: ([], ""))
    window._import_ready_file()
    assert not warnings and store.list_sources(project) == []
    assert store.list_boosty_posts(project_id=project) == []
