"""Exercise the actual Python card through its modal main-window entry point."""
from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QDialog
from full_cycle_app.projects.ui.dialogs import ProjectCardDialog
from full_cycle_app.projects.ui.card.rulate_local_viewer import RulateLocalChapterViewer
from full_cycle_app.sources.ui.chapter_editor import SourceChapterEditorDialog
from full_cycle_app.translation.ui.editor.window import TranslatedChapterEditorDialog
from desktop.card_fixture import seed_card
from desktop.metrics_fixture import seed_metrics
from desktop.quality_fixture import seed_quality

TABS = ["Проект", "Реклама", "Статистика", "Задачи", "Глоссарий",
        "Единообразие", "Перепроверка", "Логи"]


def click_tab(tabs, index, wait_for):
    bar = tabs.tabBar()
    QTest.mouseClick(bar, Qt.MouseButton.LeftButton, pos=bar.tabRect(index).center())
    wait_for(lambda: tabs.currentIndex() == index, "project card tab " + str(index))


def capture_chapter_dialog(card, table, column, expected, name, capture, wait_for, double=False):
    index = table.model().index(0, column)
    table.scrollTo(index)
    pos = table.visualRect(index).center()
    outcome = {"finished": False, "error": None}

    def inspect():
        dialog = QApplication.activeModalWidget()
        try:
            assert isinstance(dialog, expected) and dialog is not card
            if isinstance(dialog, RulateLocalChapterViewer):
                assert "synthetic-rulate-body" in dialog.reader.toPlainText()
            elif isinstance(dialog, TranslatedChapterEditorDialog):
                assert dialog.preview_edit.toPlainText() == "Короткий перевод с остатком 甲."
                assert dialog.editor_tabs.count() == 4
            else:
                assert dialog.editor.toPlainText() == "synthetic-source-body 甲乙丙"
            capture(name, dialog)
        except Exception as exc:
            outcome["error"] = exc
        finally:
            if isinstance(dialog, QDialog) and dialog is not card:
                dialog.reject()
            outcome["finished"] = True

    if double:
        QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=pos)
    QTimer.singleShot(150, inspect)
    if double:
        QTest.mouseDClick(table.viewport(), Qt.MouseButton.LeftButton, pos=pos)
    else:
        QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=pos)
    wait_for(lambda: outcome["finished"], "chapter dialog closed")
    if outcome["error"] is not None:
        raise outcome["error"]


def capture_card(window, account, capture, wait_for, state):
    store = window._project_store
    project = store.get_project_by_rulate_id(900001)
    pid = int(project["id"])
    assert int(project["account_id"]) == account
    source_ids = seed_card(store, pid, 900001)
    seed_metrics(store, pid)
    seed_quality(store, source_ids)
    window._refresh_project_row(pid)
    wait_for(lambda: window._projects_model.row_for_project_id(pid) >= 0, "project card row")
    row = window._projects_model.row_for_project_id(pid)
    table = window.projects_table
    index = table.model().index(row, 1)
    table.scrollTo(index)
    pos = table.visualRect(index).center()
    QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=pos)
    assert window._selected_project_id() == pid
    result = {"finished": False, "error": None}

    def inspect_modal():
        dialog = QApplication.activeModalWidget()
        try:
            assert isinstance(dialog, ProjectCardDialog), type(dialog)
            assert dialog.project_id == pid and dialog.isModal()
            assert [dialog.tabs.tabText(i) for i in range(dialog.tabs.count())] == TABS
            assert [dialog.workspace_tabs.tabText(i) for i in range(dialog.workspace_tabs.count())] == ["Rulate", "Источник"]
            assert dialog.tabs.currentIndex() == 0
            assert dialog.workspace_tabs.currentIndex() == 0
            assert dialog.sources_table.rowCount() == 2
            assert dialog.selected_project_source_id == source_ids[0]
            assert dialog.rulate_table.model().rowCount() == 2
            capture("card_00_project_rulate", dialog)
            capture_chapter_dialog(dialog, dialog.rulate_table, 3, RulateLocalChapterViewer,
                                   "chapter_rulate_viewer", capture, wait_for)
            click_tab(dialog.workspace_tabs, 1, wait_for)
            wait_for(lambda: dialog.toc_table.model().rowCount() == 3, "primary sparse TOC")
            capture("card_01_project_source", dialog)
            capture_chapter_dialog(dialog, dialog.toc_table, 1, SourceChapterEditorDialog,
                                   "chapter_source_editor", capture, wait_for, double=True)
            capture_chapter_dialog(dialog, dialog.toc_table, 4, TranslatedChapterEditorDialog,
                                   "chapter_translation_editor", capture, wait_for)
            sources = dialog.sources_table
            QTest.mouseClick(sources.viewport(), Qt.MouseButton.LeftButton,
                             pos=sources.visualItemRect(sources.item(1, 0)).center())
            wait_for(lambda: dialog.selected_project_source_id == source_ids[1]
                     and dialog.toc_table.model().rowCount() == 1, "secondary source TOC")
            assert dialog.rulate_table.model().rowCount() == 2
            capture("card_02_secondary_source", dialog)
            QTest.mouseClick(sources.viewport(), Qt.MouseButton.LeftButton,
                             pos=sources.visualItemRect(sources.item(0, 0)).center())
            wait_for(lambda: dialog.selected_project_source_id == source_ids[0]
                     and dialog.toc_table.model().rowCount() == 3, "primary source restored")
            for tab in range(1, len(TABS)):
                click_tab(dialog.tabs, tab, wait_for)
                capture(f"card_{tab + 2:02d}_tab_{tab}", dialog)
                if tab == 1:
                    assert dialog.ad_usage_projects_table.rowCount() == 1
                    assert dialog.ad_usage_projects_table.item(0, 2).text() == "2"
                    assert dialog.ad_usage_projects_table.item(0, 3).text() == "1"
                elif tab == 2:
                    stats = dialog.project_statistics
                    assert stats.daily_table.rowCount() == 4
                    assert stats.bookmarks_total_label.text() == "17"
                    assert stats.income_all_label.text() == "331.00"
                    click_tab(stats.details_tabs, 1, wait_for)
                    assert stats.bookmark_table.item(0, 2).text() == "17"
                    capture("card_04_statistics_bookmarks", dialog)
                    click_tab(stats.details_tabs, 0, wait_for)
                elif tab == 6:
                    assert dialog.project_post_review.summary.text().startswith("Переведённых глав: <b>4</b>")
            state["project_card"] = {"tabs": TABS, "workspace_tabs": ["Rulate", "Источник"],
                                     "source_rows": 2, "rulate_rows": 2,
                                     "primary_source_rows": 3, "secondary_source_rows": 1}
        except Exception as exc:
            result["error"] = exc
        finally:
            if isinstance(dialog, QDialog):
                dialog.reject()
            result["finished"] = True

    QTimer.singleShot(150, inspect_modal)
    QTest.mouseDClick(table.viewport(), Qt.MouseButton.LeftButton, pos=pos)
    wait_for(lambda: result["finished"], "modal card closed")
    if result["error"] is not None:
        raise result["error"]
    assert window._project_card is None and QApplication.activeModalWidget() is None
    assert len(store.list_sources(pid)) == 2
    assert len(store.list_rulate_chapter_metadata(pid)) == 2
    assert len(store.list_source_rulate_links(pid, source_ids[0])) == 2
    state["checks"].extend(["project_double_click_modal", "eight_project_card_tabs",
                            "two_independent_toc_views", "source_selection_refresh", "card_close"])
