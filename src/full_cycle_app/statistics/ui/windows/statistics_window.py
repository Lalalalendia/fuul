from __future__ import annotations

from typing import Callable

from PyQt6.QtWidgets import QMainWindow, QPushButton

from full_cycle_app.statistics.ui.dashboard import StatisticsWidget
from full_cycle_app.storage.store import ProjectStore

class StatisticsWindow(QMainWindow):
    """Non-modal top-level statistics window."""

    def __init__(
        self,
        *,
        project_store: ProjectStore,
        log_fn: Callable[[str], None] | None = None,
        open_bookmarks_fn: Callable[[], None] | None = None,
        open_effectiveness_fn: Callable[[int], None] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Статистика")
        self.setMinimumSize(1000, 650)
        self.resize(1450, 900)
        self._open_bookmarks_fn = open_bookmarks_fn
        self._open_effectiveness_fn = open_effectiveness_fn
        self._translators_window = None
        self.statistics_widget = StatisticsWidget(
            project_store=project_store,
            log_fn=log_fn,
            parent=self,
        )

        # These large analytical workspaces live in their own windows. Remove
        # their legacy tabs from the statistics widget in descending order so
        # removing one tab cannot shift the index of the other.
        detached_tabs = [
            (getattr(self.statistics_widget, "_bookmark_portfolio_tab_index", -1), "_bookmark_portfolio_tab_index"),
            (getattr(self.statistics_widget, "_effect_tab_index", -1), "_effect_tab_index"),
        ]
        for tab_index, attr_name in sorted(detached_tabs, reverse=True):
            if tab_index >= 0:
                self.statistics_widget.details_tabs.removeTab(tab_index)
                setattr(self.statistics_widget, attr_name, -1)

        self.bookmarks_button = QPushButton("🔖 Закладки")
        self.bookmarks_button.setToolTip("Открыть накопительные закладки и сравнение динамики")
        self.bookmarks_button.setEnabled(self._open_bookmarks_fn is not None)
        self.bookmarks_button.clicked.connect(self._open_bookmarks)
        self.effectiveness_button = QPushButton("🟨 Эффективность")
        self.effectiveness_button.setToolTip("Открыть дневную матрицу эффективности рекламы")
        self.effectiveness_button.setEnabled(self._open_effectiveness_fn is not None)
        self.effectiveness_button.clicked.connect(self._open_effectiveness)
        self.translators_button = QPushButton("👥 Переводчики")
        self.translators_button.setToolTip("Состав книг, доли переводчиков и распределение доходов")
        self.translators_button.clicked.connect(self._open_translators)

        # Put detached analytics next to the other statistics actions instead
        # of consuming width in the application's main project toolbar.
        toolbar = getattr(self.statistics_widget, "toolbar_layout", None)
        if toolbar is not None:
            insert_at = max(0, toolbar.count() - 2)  # before stretch + progress
            toolbar.insertWidget(insert_at, self.bookmarks_button)
            toolbar.insertWidget(insert_at + 1, self.effectiveness_button)
            toolbar.insertWidget(insert_at + 2, self.translators_button)
        self.setCentralWidget(self.statistics_widget)

    def _open_bookmarks(self) -> None:
        if self._open_bookmarks_fn is not None:
            self._open_bookmarks_fn()

    def _open_effectiveness(self) -> None:
        if self._open_effectiveness_fn is None:
            return
        account_id = int(self.statistics_widget.account_combo.currentData() or 0)
        self._open_effectiveness_fn(account_id)

    def _open_translators(self) -> None:
        from full_cycle_app.statistics.ui.windows.translators import TranslatorsWindow

        account_id = int(self.statistics_widget.account_combo.currentData() or 0)
        if self._translators_window is None:
            self._translators_window = TranslatorsWindow(project_store=self.statistics_widget.project_store, parent=self)
            first_open = True
        else:
            first_open = False
        self._translators_window.refresh_accounts(account_id)
        self._translators_window.show()
        if first_open:
            self._translators_window.showMaximized()
        self._translators_window.raise_()
        self._translators_window.activateWindow()

    def refresh_accounts(self, preferred_account_id: int | None = None) -> None:
        self.statistics_widget.refresh_accounts(preferred_account_id)
        if self._translators_window is not None and self._translators_window.isVisible():
            self._translators_window.refresh_accounts(preferred_account_id)

    def reload_summaries(self) -> None:
        self.statistics_widget.reload_summaries()
        if self._translators_window is not None and self._translators_window.isVisible():
            self._translators_window.reload()

    def closeEvent(self, event) -> None:
        self.statistics_widget.shutdown()
        if self._translators_window is not None:
            self._translators_window.close()
        super().closeEvent(event)


__all__ = [name for name in globals() if not name.startswith('__')]
