"""Small, review-first Boosty post preparation wizard.

Saving the plan does not access Boosty. Upload is a separate, confirmed action.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from PyQt6.QtCore import QDateTime, QThread, pyqtSignal, Qt, QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QDateTimeEdit, QDialog, QFileDialog, QFormLayout,
    QHBoxLayout, QHeaderView, QLabel, QMessageBox, QPushButton, QSpinBox,
    QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from .builder import DEFAULT_POST_CHAR_LIMIT
from .manager import compact_chapter_ranges, next_unplanned_chapter_run
from .service import BoostyPlanningService
from .txt_export_ui import BoostyTxtExportWorker


class _PreviewWorker(QThread):
    result_ready = pyqtSignal(object)
    failure = pyqtSignal(str)

    def __init__(self, store, options: dict):
        super().__init__()
        self.store = store
        self.options = options

    def run(self):
        try:
            posts = BoostyPlanningService(self.store).preview_project(**self.options)
            self.result_ready.emit(posts)
        except Exception as exc:
            self.failure.emit(str(exc))


class BoostyQuickPublishDialog(QDialog):
    """Next missing chapters -> preview -> append-only local queue."""

    def __init__(self, *, project_store, account: dict, book: dict, detail: dict, parent=None):
        super().__init__(parent)
        self.store = project_store
        self.account = account
        self.book = book
        self.project_id = int(book["project_id"])
        self.account_id = int(account["id"])
        self._planned = []
        self._preview_options: dict | None = None
        self._worker = None
        self._export_worker = None
        self._run_start, self._run_end, remaining = next_unplanned_chapter_run(detail)
        self.setWindowTitle("Boosty — подготовка следующих частей")
        self.resize(920, 680)
        root = QVBoxLayout(self)
        self.intro = QLabel(
            f"<b>{book['title']}</b> · Boosty: {account['creator_slug']}<br>"
            f"Следующие свободные главы: <b>{self._run_start}–{self._run_end}</b> "
            f"({self._run_end - self._run_start + 1} шт.)."
        )
        self.intro.setWordWrap(True)
        root.addWidget(self.intro)
        if remaining:
            warning = QLabel(
                f"Ещё {remaining} готовых глав находятся после разрыва или уже занятой части. "
                "Их можно подготовить отдельно — мастер не перескочит через неопределённую публикацию."
            )
            warning.setWordWrap(True)
            root.addWidget(warning)
        form = QFormLayout()
        settings = self.store.get_boosty_project_settings(self.project_id) or {}
        # Part numbers belong to the book, even if historical posts were linked
        # through an older Boosty profile.
        existing = self.store.list_boosty_post_headers(self.project_id)
        external = self.store.list_boosty_external_posts(self.project_id)
        next_part = max((int(p.get("part_number") or 0) for p in existing + external), default=0) + 1
        self.first_part = QSpinBox()
        self.first_part.setRange(1, 1_000_000)
        self.first_part.setValue(next_part)
        form.addRow("Следующая часть №:", self.first_part)
        self.max_chapters = QSpinBox()
        self.max_chapters.setRange(1, 200)
        self.max_chapters.setValue(50)
        self.max_chapters.setSuffix(" глав максимум")
        form.addRow("Глав в одной части:", self.max_chapters)
        self.char_limit = QSpinBox()
        self.char_limit.setRange(10_000, 200_000)
        self.char_limit.setSingleStep(5_000)
        self.char_limit.setValue(int(settings.get("char_limit") or DEFAULT_POST_CHAR_LIMIT))
        self.char_limit.setSuffix(" символов максимум")
        form.addRow("Лимит Boosty:", self.char_limit)
        self.access_mode = QComboBox()
        for title, mode in (
            ("По подписке", "subscribers"), ("Для всех", "public"),
            ("Подписка или разовая покупка", "subscribers_or_once"), ("Разовая покупка", "once"),
        ):
            self.access_mode.addItem(title, mode)
        idx = self.access_mode.findData(str(settings.get("access_mode") or "subscribers"))
        if idx >= 0:
            self.access_mode.setCurrentIndex(idx)
        form.addRow("Доступ к посту:", self.access_mode)
        self.level = QComboBox()
        self.level.addItem("Выберите уровень подписки", None)
        for item in self.store.list_boosty_subscription_levels(self.account_id):
            self.level.addItem(str(item["name"]), int(item["id"]))
        if settings.get("subscription_level_id"):
            idx = self.level.findData(int(settings["subscription_level_id"]))
            if idx >= 0:
                self.level.setCurrentIndex(idx)
        form.addRow("Уровень:", self.level)
        self.first_date = QDateTimeEdit()
        self.first_date.setCalendarPopup(True)
        self.first_date.setDisplayFormat("dd.MM.yyyy HH:mm")
        soon = datetime.now() + timedelta(days=1)
        raw = str(settings.get("first_publish_at") or "")
        if raw:
            try:
                prior = datetime.fromisoformat(raw)
                if prior > soon:
                    soon = prior
            except ValueError:
                pass
        self.first_date.setDateTime(QDateTime.fromString(soon.strftime("%Y-%m-%dT%H:%M"), "yyyy-MM-ddTHH:mm"))
        form.addRow("Первый пост (отложенно):", self.first_date)
        self.interval = QSpinBox()
        self.interval.setRange(1, 365)
        self.interval.setValue(int(settings.get("interval_days") or 1))
        self.interval.setSuffix(" дней")
        form.addRow("Между постами:", self.interval)
        root.addLayout(form)
        hint = QLabel(
            "Сначала программа подготавливает локальный план. В Boosty ничего не отправляется, "
            "пока вы отдельно не нажмёте «Отправить готовые» в менеджере. "
            "При превышении лимита символов часть будет короче указанного числа глав."
        )
        hint.setWordWrap(True)
        root.addWidget(hint)
        self.preview_table = QTableWidget(0, 5)
        self.preview_table.setHorizontalHeaderLabels(["Часть", "Главы", "Глав", "Символов", "Дата"]) 
        self.preview_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.preview_table.verticalHeader().hide()
        self.preview_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        root.addWidget(self.preview_table, 1)
        self.result_label = QLabel("Нажмите «Предпросмотр» — сохранения или публикации пока не будет.")
        self.result_label.setWordWrap(True)
        root.addWidget(self.result_label)
        controls = QHBoxLayout()
        self.preview_btn = QPushButton("1. Предпросмотр частей")
        self.preview_btn.clicked.connect(self.preview)
        controls.addWidget(self.preview_btn)
        self.save_btn = QPushButton("2. Сохранить в очередь")
        self.save_btn.setEnabled(False)
        self.save_btn.clicked.connect(self.save)
        controls.addWidget(self.save_btn)
        self.export_txt_btn = QPushButton("Выгрузить TXT без публикации…")
        self.export_txt_btn.setToolTip("Сохранить части из предпросмотра на диск без изменения базы")
        self.export_txt_btn.setEnabled(False)
        self.export_txt_btn.clicked.connect(self.export_preview_txt)
        controls.addWidget(self.export_txt_btn)
        controls.addStretch(1)
        close = QPushButton("Закрыть")
        close.clicked.connect(self.reject)
        controls.addWidget(close)
        root.addLayout(controls)
        for widget in (self.first_part, self.max_chapters, self.char_limit, self.interval):
            widget.valueChanged.connect(self._invalidate)
        self.access_mode.currentIndexChanged.connect(self._invalidate)
        self.access_mode.currentIndexChanged.connect(self._update_level)
        self.level.currentIndexChanged.connect(self._invalidate)
        self.first_date.dateTimeChanged.connect(self._invalidate)
        self._update_level()
        self._inputs = (
            self.first_part, self.max_chapters, self.char_limit, self.interval,
            self.access_mode, self.level, self.first_date,
        )

    def _update_level(self, *_args):
        self.level.setEnabled(self.access_mode.currentData() in ("subscribers", "subscribers_or_once"))

    def _invalidate(self, *_args):
        self._planned = []
        self._preview_options = None
        self.save_btn.setEnabled(False)
        self.export_txt_btn.setEnabled(False)
        self.preview_table.setRowCount(0)
        self.result_label.setText("Настройки изменены: выполните предпросмотр заново.")

    def _options(self) -> dict:
        mode = str(self.access_mode.currentData())
        level_id = self.level.currentData() if mode in ("subscribers", "subscribers_or_once") else None
        if mode in ("subscribers", "subscribers_or_once") and not level_id:
            raise ValueError("Сначала выберите уровень подписки этого аккаунта Boosty")
        scheduled = self.first_date.dateTime().toPyDateTime()
        if scheduled <= datetime.now() + timedelta(minutes=2):
            raise ValueError("Дата первой публикации должна быть в будущем (более чем через 2 минуты)")
        return {
            "project_id": self.project_id, "account_id": self.account_id,
            "start_chapter_index": self._run_start, "end_chapter_index": self._run_end,
            "first_part_number": self.first_part.value(),
            "first_publish_at": scheduled, "interval_days": self.interval.value(),
            "subscription_level_id": int(level_id) if level_id else None,
            "access_mode": mode, "char_limit": self.char_limit.value(),
            "max_chapters_per_part": self.max_chapters.value(),
        }

    def preview(self):
        if self._worker and self._worker.isRunning():
            return
        try:
            options = self._options()
        except Exception as exc:
            QMessageBox.warning(self, "Boosty — настройки", str(exc))
            return
        self.preview_btn.setEnabled(False)
        self.save_btn.setEnabled(False)
        self.export_txt_btn.setEnabled(False)
        self._planned = []
        self._preview_options = options.copy()
        for widget in self._inputs:
            widget.setEnabled(False)
        self.result_label.setText("Формирую предпросмотр без изменения базы…")
        worker = _PreviewWorker(self.store, options)
        self._worker = worker
        worker.result_ready.connect(self._on_preview)
        worker.failure.connect(lambda msg: self._on_preview_error(msg))
        worker.finished.connect(self._preview_finished)
        worker.start()

    def _preview_finished(self):
        self.preview_btn.setEnabled(True)
        for widget in self._inputs:
            widget.setEnabled(True)
        self._update_level()

    def _on_preview(self, posts):
        self._planned = list(posts)
        self.preview_table.setRowCount(0)
        for post in self._planned:
            row = self.preview_table.rowCount()
            self.preview_table.insertRow(row)
            fields = [post.part_number,
                      compact_chapter_ranges(ch.chapter_index for ch in post.chapters),
                      len(post.chapters), post.char_count, post.scheduled_at.strftime("%d.%m.%Y %H:%M")]
            for col, value in enumerate(fields):
                self.preview_table.setItem(row, col, QTableWidgetItem(str(value)))
        self.save_btn.setEnabled(bool(self._planned))
        self.export_txt_btn.setEnabled(bool(self._planned))
        self.result_label.setText(
            f"Подготовлено {len(self._planned)} частей. "
            "Можно сразу выгрузить в TXT без сохранения очереди и без Boosty."
        )

    def _on_preview_error(self, message: str):
        self._planned = []
        self._preview_options = None
        self.save_btn.setEnabled(False)
        self.export_txt_btn.setEnabled(False)
        self.result_label.setText("Ошибка подготовки: " + message)
        QMessageBox.warning(self, "Boosty — предпросмотр", message)

    def export_preview_txt(self):
        if not self._planned or self._export_worker is not None:
            return
        try:
            if self._options() != self._preview_options:
                raise ValueError("Настройки изменились: сначала пересчитайте предпросмотр")
        except Exception as exc:
            QMessageBox.warning(self, "Boosty — TXT", str(exc))
            return
        destination = QFileDialog.getExistingDirectory(
            self, "Куда выгрузить TXT частей?", str(Path.home())
        )
        if not destination:
            return
        levels = {int(row["id"]): str(row["name"])
                  for row in self.store.list_boosty_subscription_levels(self.account_id)}
        worker = BoostyTxtExportWorker(
            destination=destination, planned_posts=list(self._planned),
            book_title=self.book["title"], rulate_book_id=self.book.get("rulate_book_id"),
            creator_slug=self.account["creator_slug"], project_id=self.project_id,
            account_id=self.account_id, level_names=levels, parent=self,
        )
        self._export_worker = worker
        self.export_txt_btn.setEnabled(False)
        self.save_btn.setEnabled(False)
        self.preview_btn.setEnabled(False)
        for widget in self._inputs:
            widget.setEnabled(False)
        worker.progressed.connect(lambda done, total: self.result_label.setText(
            f"TXT: сохранено {done} из {total} частей…"))
        worker.exported.connect(self._on_txt_exported)
        worker.failed.connect(self._on_txt_export_failed)
        worker.finished.connect(self._on_export_finished)
        worker.start()

    def _on_txt_exported(self, result):
        self.result_label.setText(f"TXT: {result.part_count} частей в папке {result.directory}")
        QMessageBox.information(self, "Boosty — TXT готов",
            f"Сохранено {result.part_count} TXT-файлов.\n"
            "Очередь не создавалась, на Boosty ничего не отправлялось.\n\n"
            f"Папка: {result.directory}")
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(result.directory)))

    def _on_txt_export_failed(self, message: str):
        self.result_label.setText("Ошибка выгрузки TXT: " + str(message))
        QMessageBox.warning(self, "Boosty — TXT", str(message))

    def _on_export_finished(self):
        worker = self._export_worker
        self._export_worker = None
        if worker is not None:
            worker.deleteLater()
        self.preview_btn.setEnabled(True)
        self.save_btn.setEnabled(bool(self._planned))
        self.export_txt_btn.setEnabled(bool(self._planned))
        for widget in self._inputs:
            widget.setEnabled(True)
        self._update_level()

    def save(self):
        if self._export_worker is not None or not self._planned:
            return
        try:
            options = self._options()
            if options != self._preview_options:
                raise ValueError("Настройки плана изменились: создайте предпросмотр заново")
        except Exception as exc:
            QMessageBox.warning(self, "Boosty", str(exc))
            return
        first, last = self._planned[0], self._planned[-1]
        answer = QMessageBox.question(
            self, "Сохранить очередь",
            f"Аккаунт: {self.account['creator_slug']}\nКнига: {self.book['title']}\n"
            f"Создать {len(self._planned)} локальных частей (главы {first.first_chapter_index}–{last.last_chapter_index})?\n"
            "В Boosty сейчас ничего не отправится.",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self.save_btn.setEnabled(False)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self.store.save_boosty_project_settings(
                project_id=self.project_id, account_id=self.account_id,
                start_chapter_index=first.first_chapter_index, first_part_number=first.part_number,
                subscription_level_id=options["subscription_level_id"],
                first_publish_at=options["first_publish_at"], interval_days=options["interval_days"],
                char_limit=options["char_limit"], access_mode=options["access_mode"],
            )
            saved = BoostyPlanningService(self.store).save_preview(project_id=self.project_id, posts=self._planned)
        except Exception as exc:
            QMessageBox.warning(self, "Boosty — сохранение", str(exc))
            self.save_btn.setEnabled(True)
            return
        finally:
            QApplication.restoreOverrideCursor()
        QMessageBox.information(
            self, "Части сохранены",
            f"В реестре книги теперь {len(saved)} частей.\n"
            "Для отправки вернитесь в менеджер и нажмите «Отправить готовые части»."
        )
        self.accept()

    def closeEvent(self, event):
        worker = self._worker
        if worker and worker.isRunning():
            worker.wait()
        export = self._export_worker
        if export is not None and export.isRunning():
            export.wait()
        super().closeEvent(event)


__all__ = ["BoostyQuickPublishDialog"]
