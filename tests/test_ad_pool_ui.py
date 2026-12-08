from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PyQt6.QtCore import QPoint, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QDialog, QDialogButtonBox

from full_cycle_app.advertising.ui.pool import AdBookSettingsWidget, AdPoolDialog
from full_cycle_app.storage.store import ProjectStore


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def data(tmp_path, app):
    store = ProjectStore(tmp_path / "ui.sqlite3")
    aid = store.add_account(login="ui", site_user_id=1)
    pids = []
    for rid in (999, 1000, 1001):
        pid = store.add_project(account_id=aid, rulate_book_id=rid, title_ru=f"Книга {rid}",
                                rulate_url=f"https://tl.rulate.ru/book/{rid}")
        store.update_project_cover(pid, f"https://img.example/{rid}.jpg")
        pids.append(pid)
    yield store, aid, pids
    store.close()


def test_dialog_real_controls_preview_save_and_reopen(data, app):
    store, aid, (old, boundary, newest) = data
    dialog = AdPoolDialog(project_store=store, account_id=aid)
    dialog.show()
    app.processEvents()
    dialog.mode_combo.setFocus()
    QTest.keyClick(dialog.mode_combo, Qt.Key.Key_Down)
    dialog.min_id_spin.setValue(1000)
    assert dialog.mode_combo.currentData() == "new"
    assert dialog.table.item(2, 5).text() == "Ниже порога, без тега"
    # Click a real checkbox cell for the old book, not a model-only flag.
    rect = dialog.table.visualItemRect(dialog.table.item(2, 3))
    QTest.mouseClick(dialog.table.viewport(), Qt.MouseButton.LeftButton,
                     pos=rect.topLeft() + QPoint(9, rect.height() // 2))
    assert dialog.table.item(2, 3).checkState() == Qt.CheckState.Checked
    assert dialog.table.item(2, 5).text() == "В пуле"
    dialog.table.item(0, 4).setCheckState(Qt.CheckState.Checked)
    dialog.table.item(2, 2).setText("Кратко")
    assert dialog.table.item(0, 5).text() == "Убрана из новых книг"
    QTest.mouseClick(dialog.buttons.button(QDialogButtonBox.StandardButton.Save), Qt.MouseButton.LeftButton)
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert {row["id"] for row in store.list_ad_projects(account_id=aid)} == {old, boundary}
    reopened = AdPoolDialog(project_store=store, account_id=aid)
    assert reopened.mode_combo.currentData() == "new" and reopened.min_id_spin.value() == 1000
    assert reopened.table.item(2, 2).text() == "Кратко"
    assert reopened.table.item(0, 4).checkState() == Qt.CheckState.Checked
    reopened.close()


def test_dialog_cancel_does_not_persist_and_filter_keeps_edits(data, app):
    store, aid, (old, boundary, newest) = data
    dialog = AdPoolDialog(project_store=store, account_id=aid)
    dialog.table.item(2, 2).setText("Несохранённое")
    dialog.search_edit.setText("1001")
    assert dialog.table.isRowHidden(2)
    dialog.search_edit.clear()
    assert dialog.table.item(2, 2).text() == "Несохранённое"
    dialog.reject()
    assert store.get_project(old)["ad_title"] == ""
    assert store.get_account_ad_settings(aid)["ads_pool_mode"] == "all"


def test_book_widget_saves_tag_and_title_and_preserves_unsaved_edits(data, app):
    store, aid, (pid, *_) = data
    widget = AdBookSettingsWidget(project_store=store, project_id=pid, account_id=aid)
    widget.set_summary(store.get_project_ad_summary(pid))
    widget.show()
    widget.title_edit.setFocus()
    QTest.keyClicks(widget.title_edit, "Short title")
    QTest.mouseClick(widget.new_check, Qt.MouseButton.LeftButton)
    widget.set_summary(store.get_project_ad_summary(pid))
    assert widget.title_edit.text() == "Short title" and widget.new_check.isChecked()
    QTest.mouseClick(widget.save_button, Qt.MouseButton.LeftButton)
    assert store.get_project(pid)["ad_title"] == "Short title"
    assert store.get_project_ad_summary(pid)["ads_is_new"]
    assert not widget.save_button.isEnabled()
    widget.close()


def test_bulk_exclusion_skips_hidden_rows_and_can_be_reversed(data, app):
    store, aid, pids = data
    dialog = AdPoolDialog(project_store=store, account_id=aid)
    dialog.table.selectAll()
    dialog.search_edit.setText("1001")
    dialog._set_selected(4, True)
    assert dialog.table.item(0, 4).checkState() == Qt.CheckState.Checked
    assert dialog.table.item(1, 4).checkState() == Qt.CheckState.Unchecked
    dialog._set_selected(4, False)
    assert dialog.table.item(0, 4).checkState() == Qt.CheckState.Unchecked
    dialog.reject()
