from __future__ import annotations

from pathlib import Path
import threading
from time import perf_counter
from typing import Callable

from PyQt6.QtCore import QObject, QThread, Qt, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.common.performance import performance_profiler
from full_cycle_app.translation.gemini.utils.project_manager import TranslationProjectManager


_SORT_ROLE = 0x0101
_EVIDENCE_ROLE = 0x0102
_TERM_ROLE = 0x0103
_SEARCH_ROLE = 0x0104
_EVIDENCE_PAGE_SIZE = 250


class _SortItem(QTableWidgetItem):
    def __lt__(self, other) -> bool:
        if isinstance(other, QTableWidgetItem):
            left = self.data(_SORT_ROLE)
            right = other.data(_SORT_ROLE)
            if left is not None and right is not None:
                try:
                    return left < right
                except TypeError:
                    return str(left).casefold() < str(right).casefold()
        return super().__lt__(other)


def _fmt_int(value) -> str:
    try:
        return f"{int(value or 0):,}".replace(",", " ")
    except Exception:
        return "0"


def _chapter_label(context: dict, evidence: dict) -> str:
    chapter_index = int(context.get("chapter_index") or 0)
    title = str(context.get("chapter_title") or "").strip()
    if chapter_index > 0 and title:
        return f"{chapter_index}. {title}"
    if chapter_index > 0:
        return f"Глава {chapter_index}"
    path = str(evidence.get("original_path") or "").strip()
    return path or "—"


class _TermConsistencyWorker(QObject):
    finished = pyqtSignal(int, object)
    failed = pyqtSignal(int, str)

    def __init__(
        self,
        *,
        request_id: int,
        project_id: int,
        project_store: ProjectStore,
        quality_store,
        glossary: list[dict],
    ) -> None:
        super().__init__()
        self.request_id = int(request_id)
        self.project_id = int(project_id or 0)
        self.project_store = project_store
        self.quality_store = quality_store
        self.glossary = [dict(row) for row in glossary if isinstance(row, dict)]
        self._stop_event = threading.Event()

    def request_stop(self) -> None:
        self._stop_event.set()

    def run(self) -> None:
        started = perf_counter()
        try:
            with performance_profiler.span(
                "consistency",
                "book_term_audit",
                project_id=self.project_id,
                units=len(self.glossary),
                details={"glossary_terms": len(self.glossary)},
            ):
                self._run_profiled()
        except Exception as exc:
            self.failed.emit(self.request_id, str(exc))

    def _run_profiled(self) -> None:
        started = perf_counter()
        try:
            chapter_by_revision: dict[int, dict] = {}
            translated_chapters = 0
            aligned_chapters = 0
            for chapter in self.project_store.list_project_source_chapter_metadata(self.project_id):
                source_id = int(chapter.get("project_source_id") or 0)
                translation_status = str(chapter.get("translation_status") or "")
                translated_len = int(chapter.get("translated_text_len") or 0)
                if translation_status in {"translated", "edited"} or translated_len > 0:
                    translated_chapters += 1
                revision_id = int(chapter.get("translation_revision_id") or 0)
                if revision_id <= 0:
                    continue
                aligned_chapters += 1
                chapter_by_revision[revision_id] = {
                    "project_source_id": source_id,
                    "source_title": str(chapter.get("source_url") or ""),
                    "chapter_index": int(chapter.get("chapter_index") or 0),
                    "chapter_title": str(chapter.get("chapter_title") or ""),
                    "translation_status": translation_status,
                }

            revision_ids = sorted(
                chapter_by_revision,
                key=lambda rid: (
                    int(chapter_by_revision[rid].get("chapter_index") or 0),
                    rid,
                ),
            )
            if not self.glossary:
                self.finished.emit(self.request_id, {
                    "empty": True,
                    "reason": "no_glossary",
                    "translated_chapters": translated_chapters,
                    "aligned_chapters": aligned_chapters,
                    "elapsed_ms": (perf_counter() - started) * 1000.0,
                })
                return
            if not revision_ids:
                self.finished.emit(self.request_id, {
                    "empty": True,
                    "reason": "no_alignment",
                    "translated_chapters": translated_chapters,
                    "aligned_chapters": 0,
                    "elapsed_ms": (perf_counter() - started) * 1000.0,
                })
                return

            result = self.quality_store.build_project_term_consistency(
                revision_ids, self.glossary, stop_check=self._stop_event.is_set
            )
            if self._stop_event.is_set() or bool(result.get("cancelled")):
                self.finished.emit(self.request_id, {"cancelled": True})
                return
            for term in result.get("terms", []):
                for evidence in term.get("evidence", []):
                    context = dict(chapter_by_revision.get(int(evidence.get("revision_id") or 0), {}))
                    evidence["chapter"] = context
                    evidence["chapter_label"] = _chapter_label(context, evidence)
            summary = dict(result.get("summary") or {})
            summary.update({
                "translated_chapters": translated_chapters,
                "aligned_chapters": aligned_chapters,
                "unaligned_chapters": max(0, translated_chapters - aligned_chapters),
            })
            result["summary"] = summary
            result["elapsed_ms"] = (perf_counter() - started) * 1000.0
            self.finished.emit(self.request_id, result)
        except Exception:
            raise


class ProjectTermConsistencyWidget(QWidget):
    """Book-wide glossary consistency audit over stored source/translation alignment pairs."""

    chapter_open_requested = pyqtSignal(object)

    STATUS = {
        "clean": ("✅ Единообразно", "#dff3df"),
        "candidate": ("🟡 Варианты", "#fff2b8"),
        "conflict": ("🔴 Конфликт", "#ffdada"),
        "unused": ("⚪ Не встречается", "#eeeeee"),
    }
    EVIDENCE_STATUS = {
        "matched": ("✅ Совпало", "#e3f4e3"),
        "coreference": ("✅ Coreference", "#e3f4e3"),
        "candidate": ("🟡 Вариант", "#fff2b8"),
        "entity_unverified": ("🟡 Имя?", "#fff2b8"),
        "missing": ("🔴 Не найден", "#ffdada"),
        "entity_substitution": ("🔴 Подмена entity", "#ffdada"),
        "wrong_link": ("🟣 Связь", "#eadcff"),
        "unexpected": ("🟠 Лишний target", "#ffe0bf"),
    }

    def __init__(
        self,
        *,
        project_store: ProjectStore,
        project_id: int,
        glossary_provider: Callable[[], list[dict]],
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.project_store = project_store
        self.project_id = int(project_id or 0)
        self.glossary_provider = glossary_provider
        self._project_folder = Path.cwd() / "data" / "gemini" / "projects" / f"project_{self.project_id}"
        self._project_manager = None
        self._quality_store = None
        self._thread: QThread | None = None
        self._worker: _TermConsistencyWorker | None = None
        self._request_serial = 0
        self._latest_request_id = 0
        self._pending_reload = False
        self._dirty = True
        self._loaded_once = False
        self._result: dict = {}
        self._selected_term: dict | None = None
        self._selected_evidence: dict | None = None
        self._evidence_rows: list[dict] = []
        self._evidence_page = 0
        self._closing = False
        self._build_ui()

    def _ensure_quality_store(self):
        # Создаёт project quality DB только при первом открытии вкладки, не замедляя обычное открытие карточки.
        if self._quality_store is None:
            self._project_manager = TranslationProjectManager(str(self._project_folder))
            self._quality_store = self._project_manager.quality_store
        return self._quality_store

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)

        toolbar = QHBoxLayout()
        self.refresh_button = QPushButton("🔎 Проверить всю книгу")
        self.refresh_button.setToolTip("Проверить текущий глоссарий по всем переведённым главам с alignment provenance")
        self.refresh_button.clicked.connect(lambda: self.reload(force=True))
        toolbar.addWidget(self.refresh_button)
        self.only_issues = QCheckBox("Только проблемы")
        self.only_issues.setChecked(True)
        self.only_issues.stateChanged.connect(self._apply_filters)
        toolbar.addWidget(self.only_issues)
        toolbar.addWidget(QLabel("Поиск:"))
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("оригинал или перевод")
        self.search_edit.setMaximumWidth(300)
        self.search_edit.textChanged.connect(self._apply_filters)
        toolbar.addWidget(self.search_edit)
        toolbar.addStretch(1)
        self.busy = QProgressBar()
        self.busy.setRange(0, 0)
        self.busy.setFixedWidth(140)
        self.busy.setVisible(False)
        toolbar.addWidget(self.busy)
        self.load_status = QLabel("Ещё не проверено")
        toolbar.addWidget(self.load_status)
        root.addLayout(toolbar)

        self.summary_label = QLabel(
            "Проверка сравнивает термины текущего глоссария с парными source/target-фрагментами всей книги."
        )
        self.summary_label.setWordWrap(True)
        root.addWidget(self.summary_label)

        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.setChildrenCollapsible(False)

        self.term_table = QTableWidget(0, 8)
        self.term_table.setHorizontalHeaderLabels([
            "Статус", "Оригинал", "По глоссарию", "Фактические формы",
            "Совпало", "Проблем", "Вхождений", "Глав",
        ])
        self.term_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.term_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.term_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.term_table.setAlternatingRowColors(True)
        self.term_table.verticalHeader().setVisible(False)
        self.term_table.itemSelectionChanged.connect(self._on_term_selected)
        term_header = self.term_table.horizontalHeader()
        term_header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        term_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        term_header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        term_header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.term_table.setColumnWidth(0, 130)
        for col in (4, 5, 6, 7):
            self.term_table.setColumnWidth(col, 90)
        splitter.addWidget(self.term_table)

        details = QWidget()
        details_root = QVBoxLayout(details)
        details_root.setContentsMargins(0, 0, 0, 0)
        details_root.setSpacing(4)
        detail_bar = QHBoxLayout()
        self.detail_label = QLabel("Выберите термин")
        self.detail_label.setWordWrap(True)
        detail_bar.addWidget(self.detail_label, 1)
        self.evidence_prev_button = QPushButton("←")
        self.evidence_prev_button.setFixedWidth(34)
        self.evidence_prev_button.setToolTip("Предыдущая страница фрагментов")
        self.evidence_prev_button.clicked.connect(lambda: self._change_evidence_page(-1))
        detail_bar.addWidget(self.evidence_prev_button)
        self.evidence_page_label = QLabel("—")
        self.evidence_page_label.setMinimumWidth(92)
        self.evidence_page_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        detail_bar.addWidget(self.evidence_page_label)
        self.evidence_next_button = QPushButton("→")
        self.evidence_next_button.setFixedWidth(34)
        self.evidence_next_button.setToolTip("Следующая страница фрагментов")
        self.evidence_next_button.clicked.connect(lambda: self._change_evidence_page(1))
        detail_bar.addWidget(self.evidence_next_button)
        self.accept_form_button = QPushButton("✓ Допустимая форма")
        self.accept_form_button.setToolTip("Запомнить найденную форму как допустимую для этого термина проекта")
        self.accept_form_button.clicked.connect(lambda: self._set_selected_candidate(True))
        detail_bar.addWidget(self.accept_form_button)
        self.reject_form_button = QPushButton("✗ Не считать формой")
        self.reject_form_button.setToolTip("Запомнить найденную форму как отклонённую, чтобы больше не предлагать её")
        self.reject_form_button.clicked.connect(lambda: self._set_selected_candidate(False))
        detail_bar.addWidget(self.reject_form_button)
        details_root.addLayout(detail_bar)

        self.evidence_table = QTableWidget(0, 6)
        self.evidence_table.setHorizontalHeaderLabels([
            "Глава", "Статус", "Source-фрагмент", "Перевод", "Форма", "Вхождений",
        ])
        self.evidence_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.evidence_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.evidence_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.evidence_table.setAlternatingRowColors(True)
        self.evidence_table.verticalHeader().setVisible(False)
        self.evidence_table.itemSelectionChanged.connect(self._on_evidence_selected)
        self.evidence_table.cellDoubleClicked.connect(lambda _row, _col: self._open_selected_chapter())
        evidence_header = self.evidence_table.horizontalHeader()
        evidence_header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        evidence_header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        evidence_header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.evidence_table.setColumnWidth(0, 170)
        self.evidence_table.setColumnWidth(1, 120)
        self.evidence_table.setColumnWidth(4, 150)
        self.evidence_table.setColumnWidth(5, 80)
        details_root.addWidget(self.evidence_table, 1)
        splitter.addWidget(details)
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 3)
        root.addWidget(splitter, 1)
        self._refresh_evidence_pager()
        self._refresh_candidate_buttons()

    def ensure_loaded(self) -> None:
        if self._closing:
            return
        if self._dirty or not self._loaded_once:
            self.reload(force=False)

    def mark_dirty(self) -> None:
        self._dirty = True

    def reload(self, *, force: bool = False) -> None:
        if self._closing:
            return
        if self._thread is not None:
            self._pending_reload = True
            self.load_status.setText("Повторная проверка запланирована…")
            return
        glossary = list(self.glossary_provider() or []) if callable(self.glossary_provider) else []
        self._request_serial += 1
        request_id = self._request_serial
        self._latest_request_id = request_id
        self._pending_reload = False
        self.refresh_button.setEnabled(False)
        self.busy.setVisible(True)
        self.load_status.setText("Проверяю книгу в фоне…")

        try:
            quality_store = self._ensure_quality_store()
        except (OSError, RuntimeError, ValueError) as exc:
            self.refresh_button.setEnabled(True)
            self.busy.setVisible(False)
            self.load_status.setText("Ошибка")
            self.summary_label.setText(f"Не удалось открыть quality DB проекта: {exc}")
            return

        thread = QThread(self)
        worker = _TermConsistencyWorker(
            request_id=request_id,
            project_id=self.project_id,
            project_store=self.project_store,
            quality_store=quality_store,
            glossary=glossary,
        )
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(self._on_worker_finished)
        worker.failed.connect(self._on_worker_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        worker.finished.connect(worker.deleteLater)
        worker.failed.connect(worker.deleteLater)
        thread.finished.connect(self._on_thread_finished)
        self._thread = thread
        self._worker = worker
        thread.start()

    def _on_worker_finished(self, request_id: int, payload: object) -> None:
        if int(request_id) != int(self._latest_request_id):
            return
        self._result = dict(payload) if isinstance(payload, dict) else {}
        self._apply_result()
        self._dirty = False
        self._loaded_once = True

    def _on_worker_failed(self, request_id: int, message: str) -> None:
        if int(request_id) != int(self._latest_request_id):
            return
        self.load_status.setText("Ошибка")
        self.summary_label.setText(f"Не удалось проверить единообразие: {message}")

    def _on_thread_finished(self) -> None:
        thread = self._thread
        self._thread = None
        self._worker = None
        if thread is not None:
            thread.deleteLater()
        if self._closing:
            return
        self.refresh_button.setEnabled(True)
        self.busy.setVisible(False)
        if self._pending_reload:
            self._pending_reload = False
            self.reload(force=True)

    def _apply_result(self) -> None:
        # Показывает book-wide terminology summary с отдельными coreference и entity-substitution метриками.
        result = self._result
        if result.get("cancelled"):
            self.load_status.setText("Проверка остановлена")
            return
        if result.get("empty"):
            reason = str(result.get("reason") or "")
            if reason == "no_glossary":
                text = "Глоссарий пуст. Сначала добавьте или сгенерируйте термины."
            elif reason == "no_alignment":
                text = (
                    "Нет переведённых глав с alignment provenance. "
                    "Старые или вручную заменённые переводы без provenance проверить по языковым парам нельзя."
                )
            else:
                text = "Нет данных для проверки единообразия."
            self.term_table.setRowCount(0)
            self._evidence_rows = []
            self._evidence_page = 0
            self.evidence_table.setRowCount(0)
            self._refresh_evidence_pager()
            self.summary_label.setText(text)
            self.load_status.setText("Нет данных")
            return

        summary = dict(result.get("summary") or {})
        self.summary_label.setText(
            f"Терминологическая консистентность: <b>{float(summary.get('consistency_pct') or 0.0):.1f}%</b> · "
            f"глоссарий: {_fmt_int(summary.get('glossary_terms'))} · используется: {_fmt_int(summary.get('used_terms'))} · "
            f"единообразно: {_fmt_int(summary.get('clean_terms'))} · с проблемами/вариантами: {_fmt_int(summary.get('issue_terms'))} · "
            f"вхождений: {_fmt_int(summary.get('total_occurrences'))} · lexical: {_fmt_int(summary.get('matched_occurrences'))} · "
            f"coreference: {_fmt_int(summary.get('coreference_occurrences'))} · подмен entity: {_fmt_int(summary.get('entity_substitution_occurrences'))} · "
            f"кандидатов: {_fmt_int(summary.get('candidate_occurrences'))} · пропусков: {_fmt_int(summary.get('missing_occurrences'))} · "
            f"глав с alignment: {_fmt_int(summary.get('chapters_analyzed'))}/{_fmt_int(summary.get('translated_chapters'))}."
        )
        self.load_status.setText(f"Проверено за {float(result.get('elapsed_ms') or 0.0) / 1000.0:.1f} с")
        self._fill_terms(list(result.get("terms") or []))

    @staticmethod
    def _forms_text(term: dict) -> str:
        parts = []
        for row in term.get("used_forms", []) or []:
            form = str(row.get("form") or "").strip()
            if form:
                parts.append(f"{form} ×{int(row.get('count') or 0)}")
        for row in term.get("candidate_forms", []) or []:
            form = str(row.get("form") or "").strip()
            if form:
                parts.append(f"? {form} ×{int(row.get('count') or 0)}")
        return "; ".join(parts) or "—"

    def _fill_terms(self, terms: list[dict]) -> None:
        # Заполняет термины и показывает в tooltip отдельные lexical/coreference/entity показатели.
        table = self.term_table
        table.setUpdatesEnabled(False)
        table.setSortingEnabled(False)
        try:
            table.setRowCount(len(terms))
            for row_idx, term in enumerate(terms):
                status = str(term.get("status") or "unused")
                status_label, status_color = self.STATUS.get(status, (status, "#ffffff"))
                forms_text = self._forms_text(term)
                searchable = " ".join([
                    str(term.get("source_term") or ""),
                    str(term.get("canonical_target") or ""),
                    forms_text,
                ]).casefold()
                tooltip = (
                    f"Lexical совпадения: {int(term.get('matched_occurrences') or 0)}/{int(term.get('total_occurrences') or 0)}\n"
                    f"Coreference: {int(term.get('coreference_occurrences') or 0)}\n"
                    f"Подмены entity: {int(term.get('entity_substitution_occurrences') or 0)}\n"
                    f"Непроверенные entity: {int(term.get('entity_unverified_occurrences') or 0)}\n"
                    f"Кандидаты: {int(term.get('candidate_occurrences') or 0)}\n"
                    f"Пропуски: {int(term.get('missing_occurrences') or 0)}\n"
                    f"Ошибки связи: {int(term.get('wrong_link_occurrences') or 0)}\n"
                    f"Лишние target-вхождения: {int(term.get('unexpected_occurrences') or 0)}"
                )
                values = [
                    (status_label, {"conflict": 0, "candidate": 1, "clean": 2, "unused": 3}.get(status, 9)),
                    (str(term.get("source_term") or ""), str(term.get("source_term") or "").casefold()),
                    (str(term.get("canonical_target") or ""), str(term.get("canonical_target") or "").casefold()),
                    (forms_text, forms_text.casefold()),
                    (f"{float(term.get('consistency_pct') or 0.0):.1f}%", float(term.get("consistency_pct") or 0.0)),
                    (_fmt_int(term.get("issue_count")), int(term.get("issue_count") or 0)),
                    (_fmt_int(term.get("total_occurrences")), int(term.get("total_occurrences") or 0)),
                    (_fmt_int(term.get("chapters_count")), int(term.get("chapters_count") or 0)),
                ]
                for col, (display, sort_value) in enumerate(values):
                    item = _SortItem(str(display))
                    item.setData(_SORT_ROLE, sort_value)
                    if col == 0:
                        item.setData(_TERM_ROLE, term)
                        item.setData(_SEARCH_ROLE, searchable)
                    if col == 0:
                        item.setBackground(QColor(status_color))
                    if col >= 4:
                        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    item.setToolTip(tooltip)
                    table.setItem(row_idx, col, item)
        finally:
            table.setSortingEnabled(True)
            table.setUpdatesEnabled(True)
        self._apply_filters()
        for row in range(table.rowCount()):
            if not table.isRowHidden(row):
                table.selectRow(row)
                break

    def _apply_filters(self, *_args) -> None:
        needle = self.search_edit.text().strip().casefold()
        issues_only = self.only_issues.isChecked()
        for row in range(self.term_table.rowCount()):
            item = self.term_table.item(row, 0)
            term = item.data(_TERM_ROLE) if item is not None else None
            if not isinstance(term, dict):
                self.term_table.setRowHidden(row, True)
                continue
            status = str(term.get("status") or "")
            searchable = str(item.data(_SEARCH_ROLE) or "")
            hidden = bool(
                (issues_only and status not in {"conflict", "candidate"})
                or (bool(needle) and needle not in searchable)
            )
            self.term_table.setRowHidden(row, hidden)

    def _on_term_selected(self) -> None:
        rows = self.term_table.selectionModel().selectedRows() if self.term_table.selectionModel() is not None else []
        if not rows:
            self._selected_term = None
            self._evidence_rows = []
            self._evidence_page = 0
            self.evidence_table.setRowCount(0)
            self.detail_label.setText("Выберите термин")
            self._selected_evidence = None
            self._refresh_evidence_pager()
            self._refresh_candidate_buttons()
            return
        item = self.term_table.item(rows[0].row(), 0)
        term = item.data(_TERM_ROLE) if item is not None else None
        self._selected_term = dict(term) if isinstance(term, dict) else None
        self._fill_evidence(list(self._selected_term.get("evidence") or []) if self._selected_term else [])

    def _fill_evidence(self, evidence_rows: list[dict]) -> None:
        # Сортирует evidence так, чтобы настоящие entity conflicts были выше coreference и чистых совпадений.
        status_order = {
            "entity_substitution": 0, "missing": 1, "wrong_link": 2, "unexpected": 3,
            "entity_unverified": 4, "candidate": 5, "coreference": 6, "matched": 7,
        }
        self._evidence_rows = sorted(
            evidence_rows,
            key=lambda row: (
                status_order.get(str(row.get("status") or ""), 9),
                int((row.get("chapter") or {}).get("chapter_index") or 0),
                str(row.get("source_unit_id") or ""),
            ),
        )
        self._evidence_page = 0
        self._render_evidence_page()

    def _render_evidence_page(self) -> None:
        total = len(self._evidence_rows)
        page_count = max(1, (total + _EVIDENCE_PAGE_SIZE - 1) // _EVIDENCE_PAGE_SIZE)
        self._evidence_page = max(0, min(self._evidence_page, page_count - 1))
        start = self._evidence_page * _EVIDENCE_PAGE_SIZE
        end = min(total, start + _EVIDENCE_PAGE_SIZE)
        evidence_rows = self._evidence_rows[start:end]
        table = self.evidence_table
        table.blockSignals(True)
        table.setUpdatesEnabled(False)
        try:
            table.setRowCount(len(evidence_rows))
            for row_idx, evidence in enumerate(evidence_rows):
                status = str(evidence.get("status") or "")
                status_label, color = self.EVIDENCE_STATUS.get(status, (status, "#ffffff"))
                form = str(evidence.get("candidate_form") or "")
                if not form:
                    matched = list(evidence.get("matched_forms") or [])
                    form = ", ".join(str(value) for value in matched if str(value).strip())
                values = [
                    str(evidence.get("chapter_label") or "—"),
                    status_label,
                    str(evidence.get("source_text") or ""),
                    str(evidence.get("translated_text") or ""),
                    form or "—",
                    _fmt_int(evidence.get("occurrence_count")),
                ]
                for col, display in enumerate(values):
                    item = QTableWidgetItem(display)
                    if col == 0:
                        item.setData(_EVIDENCE_ROLE, evidence)
                    item.setToolTip(str(evidence.get("message") or ""))
                    if col == 1:
                        item.setBackground(QColor(color))
                    if col in (1, 5):
                        item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                    table.setItem(row_idx, col, item)
        finally:
            table.setUpdatesEnabled(True)
            table.blockSignals(False)
        term = self._selected_term or {}
        shown = f"{start + 1}–{end}" if total else "0"
        self.detail_label.setText(
            f"{str(term.get('source_term') or '')} → {str(term.get('canonical_target') or '')} · "
            f"совпало {int(term.get('matched_occurrences') or 0)}/{int(term.get('total_occurrences') or 0)} · "
            f"фрагменты {shown} из {total}"
        )
        self._selected_evidence = None
        self._refresh_evidence_pager()
        self._refresh_candidate_buttons()

    def _change_evidence_page(self, delta: int) -> None:
        if not self._evidence_rows:
            return
        page_count = max(1, (len(self._evidence_rows) + _EVIDENCE_PAGE_SIZE - 1) // _EVIDENCE_PAGE_SIZE)
        new_page = max(0, min(self._evidence_page + int(delta), page_count - 1))
        if new_page == self._evidence_page:
            return
        self._evidence_page = new_page
        self._render_evidence_page()

    def _refresh_evidence_pager(self) -> None:
        total = len(self._evidence_rows)
        page_count = max(1, (total + _EVIDENCE_PAGE_SIZE - 1) // _EVIDENCE_PAGE_SIZE)
        current = min(self._evidence_page, page_count - 1) + 1
        self.evidence_page_label.setText(f"{current}/{page_count}" if total else "—")
        self.evidence_prev_button.setEnabled(total > 0 and self._evidence_page > 0)
        self.evidence_next_button.setEnabled(total > 0 and self._evidence_page + 1 < page_count)

    def _on_evidence_selected(self) -> None:
        rows = self.evidence_table.selectionModel().selectedRows() if self.evidence_table.selectionModel() is not None else []
        if not rows:
            self._selected_evidence = None
        else:
            item = self.evidence_table.item(rows[0].row(), 0)
            evidence = item.data(_EVIDENCE_ROLE) if item is not None else None
            self._selected_evidence = dict(evidence) if isinstance(evidence, dict) else None
        self._refresh_candidate_buttons()

    def _open_selected_chapter(self) -> None:
        evidence = self._selected_evidence or {}
        chapter = evidence.get("chapter") if isinstance(evidence.get("chapter"), dict) else {}
        source_id = int(chapter.get("project_source_id") or 0)
        chapter_index = int(chapter.get("chapter_index") or 0)
        if source_id <= 0 or chapter_index <= 0:
            return
        self.chapter_open_requested.emit({
            "project_id": self.project_id,
            "project_source_id": source_id,
            "chapter_index": chapter_index,
        })
        self.mark_dirty()

    def _refresh_candidate_buttons(self) -> None:
        evidence = self._selected_evidence or {}
        term = self._selected_term or {}
        candidate = str(evidence.get("candidate_form") or "").strip()
        enabled = (
            str(evidence.get("status") or "") == "candidate"
            and bool(candidate)
            and bool(str(term.get("source_term") or "").strip())
            and bool(str(term.get("canonical_target") or "").strip())
        )
        self.accept_form_button.setEnabled(enabled)
        self.reject_form_button.setEnabled(enabled)

    def _set_selected_candidate(self, accepted: bool) -> None:
        evidence = self._selected_evidence or {}
        term = self._selected_term or {}
        candidate = str(evidence.get("candidate_form") or "").strip()
        source_term = str(term.get("source_term") or "").strip()
        canonical = str(term.get("canonical_target") or "").strip()
        if not candidate or not source_term or not canonical:
            return
        try:
            self._ensure_quality_store().set_project_term_form_decision(
                source_term, canonical, candidate, accepted=accepted
            )
        except (OSError, RuntimeError, ValueError) as exc:
            QMessageBox.warning(self, "Единообразие", f"Не удалось сохранить решение: {exc}")
            return
        self.mark_dirty()
        action = "допустимая" if accepted else "отклонённая"
        self.load_status.setText(f"Форма «{candidate}» сохранена как {action}; перепроверяю…")
        self.reload(force=True)

    def shutdown(self) -> None:
        self._closing = True
        self._pending_reload = False
        worker = self._worker
        if worker is not None:
            worker.request_stop()
        thread = self._thread
        if thread is not None and thread.isRunning():
            thread.quit()
            thread.wait(30000)
        self._thread = None
        self._worker = None
