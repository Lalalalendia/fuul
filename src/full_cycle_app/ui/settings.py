from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QDialog, QDialogButtonBox, QMessageBox, QTabWidget, QVBoxLayout, QWidget

from full_cycle_app.storage.backup import DatabaseBackupManager
from full_cycle_app.common.performance import PerformanceProfiler
from full_cycle_app.storage.ui.backups import DatabaseBackupsDialog
from full_cycle_app.sources.ui.parser_profiles import ParserProfilesDialog
from full_cycle_app.sources.ui.monitoring import SourceMonitoringSettingsWidget
from full_cycle_app.ui.performance import PerformanceDiagnosticsDialog


class SettingsDialog(QDialog):
    TAB_PROFILE = 0
    TAB_BACKUPS = 1
    TAB_PARSER_PROFILES = 2
    TAB_API_KEYS = 3
    TAB_SOURCE_MONITOR = 4
    TAB_DATA = 5

    def __init__(
        self,
        *,
        profiler: PerformanceProfiler,
        backup_manager: DatabaseBackupManager,
        settings_manager,
        settings_manager_provider=None,
        initial_tab: int = 0,
        parent=None,
    ) -> None:
        # Объединяет сервисные настройки главного окна, включая постоянный пул Gemini API keys.
        super().__init__(parent)
        self.setWindowTitle("Настройки")
        self.resize(1220, 800)

        root = QVBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        self.tabs = QTabWidget(self)
        root.addWidget(self.tabs, 1)

        self._profiler = profiler
        self._backup_manager = backup_manager
        self._settings_manager = settings_manager
        self._settings_manager_provider = settings_manager_provider
        self._loaded_pages: dict[int, QWidget] = {}
        self._page_attributes = (
            "profile_page", "backups_page", "parser_profiles_page", "api_keys_page",
            "source_monitor_page", "data_page",
        )
        for attribute in self._page_attributes:
            setattr(self, attribute, QWidget(self.tabs))

        self.tabs.addTab(self.profile_page, "Профиль")
        self.tabs.addTab(self.backups_page, "Бэкапы")
        self.tabs.addTab(self.parser_profiles_page, "Профили парсера")
        self.tabs.addTab(self.api_keys_page, "API-ключи")
        self.tabs.addTab(self.source_monitor_page, "Обновление источников")
        self.tabs.addTab(self.data_page, "Данные")
        self.tabs.setCurrentIndex(max(0, min(int(initial_tab), self.tabs.count() - 1)))
        self.tabs.currentChanged.connect(self._ensure_page)
        self._ensure_page(self.tabs.currentIndex())

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, parent=self)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText("Закрыть")
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)

    def _create_page(self, index: int) -> QWidget:
        if index == self.TAB_PROFILE:
            return PerformanceDiagnosticsDialog(profiler=self._profiler, parent=self.tabs, embedded=True)
        if index == self.TAB_BACKUPS:
            return DatabaseBackupsDialog(manager=self._backup_manager, parent=self.tabs, embedded=True)
        if index == self.TAB_PARSER_PROFILES:
            return ParserProfilesDialog(parent=self.tabs, embedded=True)
        if index == self.TAB_API_KEYS:
            from full_cycle_app.translation.ui.settings import GeminiApiKeysSettingsWidget
            if self._settings_manager is None and callable(self._settings_manager_provider):
                self._settings_manager = self._settings_manager_provider()
            return GeminiApiKeysSettingsWidget(settings_manager=self._settings_manager, parent=self.tabs)
        if index == self.TAB_SOURCE_MONITOR:
            return SourceMonitoringSettingsWidget(parent=self.tabs)
        from full_cycle_app.ui.data_import import LegacyDataImportWidget
        return LegacyDataImportWidget(parent=self.tabs)

    def _ensure_page(self, index: int) -> None:
        if index in self._loaded_pages or not 0 <= index < len(self._page_attributes):
            return
        old = self.tabs.widget(index)
        label = self.tabs.tabText(index)
        page = self._create_page(index)
        page.setWindowFlags(Qt.WindowType.Widget)
        self._loaded_pages[index] = page
        setattr(self, self._page_attributes[index], page)
        self.tabs.blockSignals(True)
        try:
            self.tabs.removeTab(index)
            self.tabs.insertTab(index, page, label)
            self.tabs.setCurrentIndex(index)
        finally:
            self.tabs.blockSignals(False)
        old.deleteLater()

    def _backups_busy(self) -> bool:
        page = self._loaded_pages.get(self.TAB_BACKUPS)
        return page is not None and page.is_busy()

    def reject(self) -> None:
        if self._backups_busy():
            QMessageBox.information(self, "Резервная копия", "Дождитесь завершения создания или проверки резервной копии")
            return
        super().reject()

    def closeEvent(self, event) -> None:
        if self._backups_busy():
            event.ignore()
            QMessageBox.information(self, "Резервная копия", "Дождитесь завершения создания или проверки резервной копии")
            return
        super().closeEvent(event)
