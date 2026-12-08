from __future__ import annotations

import html
import re

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QBrush, QColor, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import (
    QGraphicsPathItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsTextItem,
    QGraphicsView,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from full_cycle_app.quality.ui.alignment_layout import build_alignment_positions


def _term_issue_group_key(issue: dict) -> tuple[str, str, str, str, str, str]:
    # Строит стабильный UI-key для сворачивания одинаковых term-QC сообщений без потери raw findings.
    return (
        str(issue.get("severity") or ""),
        str(issue.get("kind") or ""),
        str(issue.get("source_term") or ""),
        str(issue.get("canonical_target") or ""),
        str(issue.get("candidate_form") or ""),
        str(issue.get("message") or ""),
    )


def _highlight_terms_html(text: str, terms: list[str]) -> str:
    # Экранирует карточку и подсвечивает найденные term-QC формы без изменения исходного текста.
    source = str(text or "")
    unique = list(dict.fromkeys(term for term in (str(value or "").strip() for value in terms) if term))
    if not unique:
        return html.escape(source).replace("\n", "<br>")
    pattern = re.compile("|".join(re.escape(term) for term in sorted(unique, key=len, reverse=True)), re.IGNORECASE)
    parts = []
    cursor = 0
    for match in pattern.finditer(source):
        parts.append(html.escape(source[cursor:match.start()]).replace("\n", "<br>"))
        parts.append(f'<span style="background-color:#FFE082;font-weight:600">{html.escape(match.group(0))}</span>')
        cursor = match.end()
    parts.append(html.escape(source[cursor:]).replace("\n", "<br>"))
    return "".join(parts)


class _AlignmentNodeItem(QGraphicsRectItem):
    def __init__(self, *, kind: str, item_id: str, text: str, width: float, on_clicked, highlights: list[str] | None = None):
        # Создаёт компактную кликабельную source/target карточку и подсвечивает term-QC фрагменты внутри текста.
        super().__init__()
        self.kind = str(kind)
        self.item_id = str(item_id)
        self._on_clicked = on_clicked
        self._text_item = QGraphicsTextItem(self)
        self._text_item.setHtml(_highlight_terms_html(str(text or ""), list(highlights or [])))
        self._text_item.setTextWidth(float(width) - 16.0)
        self._text_item.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self._text_item.setPos(8.0, 4.0)
        height = max(34.0, self._text_item.boundingRect().height() + 8.0)
        self.setRect(0.0, 0.0, float(width), height)
        self.setBrush(QBrush(QColor("#FFFFFF")))
        self.setPen(QPen(QColor("#B7B7B7"), 1.0))
        self.setAcceptedMouseButtons(Qt.MouseButton.LeftButton)

    def mousePressEvent(self, event) -> None:
        # Передаёт выбор карточки владельцу графа и сохраняет обычную обработку graphics scene.
        self._on_clicked(self.kind, self.item_id)
        super().mousePressEvent(event)

    def set_visual_state(self, *, selected: bool, connected: bool, issue_level: str = "") -> None:
        # Обновляет подсветку выбора, term-QC проблемы и соседей по effective graph.
        if selected:
            self.setBrush(QBrush(QColor("#FFF2A8")))
            self.setPen(QPen(QColor("#C58B00"), 2.2))
        elif issue_level == "error":
            self.setBrush(QBrush(QColor("#FFE4E4")))
            self.setPen(QPen(QColor("#C84C4C"), 2.0))
        elif issue_level == "warning":
            self.setBrush(QBrush(QColor("#FFF7CF")))
            self.setPen(QPen(QColor("#C58B00"), 1.7))
        elif connected:
            self.setBrush(QBrush(QColor("#E7F6E7")))
            self.setPen(QPen(QColor("#6E9F6E"), 1.5))
        else:
            self.setBrush(QBrush(QColor("#FFFFFF")))
            self.setPen(QPen(QColor("#B7B7B7"), 1.0))


class _AlignmentEdgeItem(QGraphicsPathItem):
    def __init__(self, *, source_unit_id: str, target_fragment_id: str, edge_source: str, on_clicked):
        # Создаёт кликабельную линию одной effective alignment связи.
        super().__init__()
        self.source_unit_id = str(source_unit_id)
        self.target_fragment_id = str(target_fragment_id)
        self.edge_source = str(edge_source or "machine")
        self._on_clicked = on_clicked
        self.setAcceptedMouseButtons(Qt.MouseButton.LeftButton)
        self.setZValue(-1.0)

    def mousePressEvent(self, event) -> None:
        # Выбирает оба конца связи при клике непосредственно по линии.
        self._on_clicked(self.source_unit_id, self.target_fragment_id)
        super().mousePressEvent(event)

    def set_visual_state(self, *, selected: bool) -> None:
        # Различает review-add и machine edge, усиливая выбранную связь.
        if selected:
            self.setPen(QPen(QColor("#D97904"), 3.2))
        elif self.edge_source == "review_add":
            self.setPen(QPen(QColor("#3478C7"), 2.0))
        else:
            self.setPen(QPen(QColor("#909090"), 1.35))


class AlignmentReviewWidget(QWidget):
    def __init__(self, *, quality_store, glossary_provider=None, parent=None):
        # Создаёт visual review и glossary term-QC поверх immutable machine provenance одной translation revision.
        super().__init__(parent)
        self._quality_store = quality_store
        self._glossary_provider = glossary_provider
        self._revision_id = 0
        self._snapshot: dict = {}
        self._selected_source_id = ""
        self._selected_target_id = ""
        self._source_items: dict[str, _AlignmentNodeItem] = {}
        self._target_items: dict[str, _AlignmentNodeItem] = {}
        self._edge_items: dict[tuple[str, str], _AlignmentEdgeItem] = {}
        self._term_qc: dict = {}
        self._term_issues: list[dict] = []
        self._selected_term_issue: dict | None = None
        self._selected_term_issue_index = -1
        self._term_issue_row_by_index: dict[int, int] = {}
        self._build_ui()
        self.clear("Для этой главы ещё нет стабильного alignment provenance.")

    def _build_ui(self) -> None:
        # Строит единый прокручиваемый canvas с двумя колонками и review controls.
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        toolbar = QHBoxLayout()
        self.status_label = QLabel("")
        self.status_label.setWordWrap(True)
        self.link_button = QPushButton("Связать")
        self.link_button.clicked.connect(lambda: self._set_pair_connected(True))
        self.unlink_button = QPushButton("Убрать связь")
        self.unlink_button.clicked.connect(lambda: self._set_pair_connected(False))
        self.reset_button = QPushButton("Сбросить к machine")
        self.reset_button.clicked.connect(self._reset_pair_to_machine)
        toolbar.addWidget(self.status_label, 1)
        toolbar.addWidget(self.link_button)
        toolbar.addWidget(self.unlink_button)
        toolbar.addWidget(self.reset_button)
        root.addLayout(toolbar)

        self.scene = QGraphicsScene(self)
        self.view = QGraphicsView(self.scene)
        self.view.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self.view.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.view.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.view.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        root.addWidget(self.view, 1)

        term_header = QHBoxLayout()
        self.term_qc_label = QLabel("Терминологический QC: —")
        self.term_prev_button = QPushButton("◀ Проблема")
        self.term_prev_button.clicked.connect(lambda: self._goto_term_issue(-1))
        self.term_next_button = QPushButton("Проблема ▶")
        self.term_next_button.clicked.connect(lambda: self._goto_term_issue(1))
        self.term_refresh_button = QPushButton("Перепроверить термины")
        self.term_refresh_button.clicked.connect(self._refresh_term_qc)
        self.term_accept_button = QPushButton("✓ Здесь всё правильно")
        self.term_accept_button.clicked.connect(lambda: self._learn_selected_term_form(True))
        self.term_reject_button = QPushButton("✗ Не считать формой")
        self.term_reject_button.clicked.connect(lambda: self._learn_selected_term_form(False))
        term_header.addWidget(self.term_qc_label, 1)
        term_header.addWidget(self.term_prev_button)
        term_header.addWidget(self.term_next_button)
        term_header.addWidget(self.term_refresh_button)
        term_header.addWidget(self.term_accept_button)
        term_header.addWidget(self.term_reject_button)
        root.addLayout(term_header)
        self.term_issue_list = QListWidget()
        self.term_issue_list.setMaximumHeight(145)
        self.term_issue_list.itemClicked.connect(self._on_term_issue_selected)
        root.addWidget(self.term_issue_list)
        self._refresh_term_controls()

    def clear(self, message: str = "") -> None:
        # Очищает canvas и блокирует review actions при отсутствии актуального provenance.
        self._revision_id = 0
        self._snapshot = {}
        self._selected_source_id = ""
        self._selected_target_id = ""
        self._source_items = {}
        self._target_items = {}
        self._edge_items = {}
        self._term_qc = {}
        self._term_issues = []
        self._selected_term_issue = None
        self._selected_term_issue_index = -1
        self._term_issue_row_by_index = {}
        self.scene.clear()
        self.status_label.setText(str(message or ""))
        self._clear_term_qc()
        self._refresh_controls()

    def load_revision(self, revision_id: int) -> None:
        # Загружает UI-ready snapshot указанной immutable revision и рисует effective graph.
        rid = int(revision_id or 0)
        if rid <= 0:
            self.clear("Alignment недоступен: перевод был отредактирован вручную или provenance отсутствует.")
            return
        try:
            snapshot = self._quality_store.build_alignment_review_snapshot(rid)
        except (KeyError, RuntimeError, ValueError) as exc:
            self.clear(f"Alignment недоступен: {exc}")
            return
        previous_source = self._selected_source_id
        previous_target = self._selected_target_id
        self._revision_id = rid
        self._snapshot = snapshot
        source_ids = {item["source_unit_id"] for item in snapshot.get("source_units", [])}
        target_ids = {item["target_fragment_id"] for item in snapshot.get("target_fragments", [])}
        self._selected_source_id = previous_source if previous_source in source_ids else ""
        self._selected_target_id = previous_target if previous_target in target_ids else ""
        self._term_qc = {}
        self._term_issues = []
        self._selected_term_issue = None
        self._selected_term_issue_index = -1
        self._term_issue_row_by_index = {}
        self._render_snapshot()
        self._refresh_term_qc()

    def _render_snapshot(self) -> None:
        # Рисует плотную target-колонку и автоматически выравнивает source по effective edges без изменения порядка.
        self.scene.clear()
        self._source_items = {}
        self._target_items = {}
        self._edge_items = {}
        node_width = 340.0
        left_x = 18.0
        target_x = 510.0
        top_y = 42.0

        left_title = self.scene.addText("Оригинал")
        left_title.setPos(left_x, 8.0)
        target_title = self.scene.addText("Перевод")
        target_title.setPos(target_x, 8.0)

        source_sizes = []
        for index, source in enumerate(self._snapshot.get("source_units", []), start=1):
            source_id = str(source.get("source_unit_id") or "")
            label = f"#{index}  {str(source.get('source_text') or '')}"
            item = _AlignmentNodeItem(
                kind="source", item_id=source_id, text=label, width=node_width, on_clicked=self._on_node_clicked,
                highlights=self._issue_highlights("source", source_id),
            )
            item.setToolTip(source_id)
            self.scene.addItem(item)
            self._source_items[source_id] = item
            source_sizes.append((source_id, item.rect().height()))

        target_sizes = []
        for index, target in enumerate(self._snapshot.get("target_fragments", []), start=1):
            target_id = str(target.get("target_fragment_id") or "")
            label = f"#{index}  {str(target.get('translated_text') or '')}"
            item = _AlignmentNodeItem(
                kind="target", item_id=target_id, text=label, width=node_width, on_clicked=self._on_node_clicked,
                highlights=self._issue_highlights("target", target_id),
            )
            item.setToolTip(target_id)
            self.scene.addItem(item)
            self._target_items[target_id] = item
            target_sizes.append((target_id, item.rect().height()))

        edge_keys = [
            (str(edge.get("source_unit_id") or ""), str(edge.get("target_fragment_id") or ""))
            for edge in self._snapshot.get("effective_edges", [])
        ]
        source_positions, target_positions, bottom = build_alignment_positions(
            source_sizes, target_sizes, edge_keys, top_y=top_y, source_gap=3.0, target_gap=1.0,
        )
        for source_id, item in self._source_items.items():
            item.setPos(left_x, source_positions.get(source_id, top_y))
        for target_id, item in self._target_items.items():
            item.setPos(target_x, target_positions.get(target_id, top_y))

        for edge in self._snapshot.get("effective_edges", []):
            source_id = str(edge.get("source_unit_id") or "")
            target_id = str(edge.get("target_fragment_id") or "")
            source_item = self._source_items.get(source_id)
            target_item = self._target_items.get(target_id)
            if source_item is None or target_item is None:
                continue
            path = self._edge_path(source_item, target_item)
            edge_item = _AlignmentEdgeItem(
                source_unit_id=source_id,
                target_fragment_id=target_id,
                edge_source=str(edge.get("edge_source") or "machine"),
                on_clicked=self._on_edge_clicked,
            )
            edge_item.setPath(path)
            edge_item.setToolTip(str(edge.get("alignment_kind") or "alignment"))
            self.scene.addItem(edge_item)
            self._edge_items[(source_id, target_id)] = edge_item

        self.scene.setSceneRect(0.0, 0.0, target_x + node_width + 24.0, max(bottom, 240.0) + 16.0)
        self._update_selection_visuals()

    def _issue_highlights(self, kind: str, item_id: str) -> list[str]:
        # Возвращает проблемные glossary-термины, которые нужно подсветить прямо внутри конкретной карточки.
        issue_key = "source_unit_ids" if kind == "source" else "target_fragment_ids"
        highlights = []
        for issue in self._term_issues:
            if str(item_id) not in {str(value) for value in issue.get(issue_key, [])}:
                continue
            if kind == "source":
                value = str(issue.get("source_term") or "").strip()
            else:
                value = str(issue.get("candidate_form") or issue.get("canonical_target") or "").strip()
            if value:
                highlights.append(value)
        return list(dict.fromkeys(highlights))

    def _edge_path(self, source_item: _AlignmentNodeItem, target_item: _AlignmentNodeItem) -> QPainterPath:
        # Строит плавную кривую между правым центром source и левым центром target без захода в карточки.
        source_rect = source_item.sceneBoundingRect()
        target_rect = target_item.sceneBoundingRect()
        start = source_rect.center()
        start.setX(source_rect.right())
        end = target_rect.center()
        end.setX(target_rect.left())
        mid_x = (start.x() + end.x()) / 2.0
        path = QPainterPath(start)
        path.cubicTo(mid_x, start.y(), mid_x, end.y(), end.x(), end.y())
        return path

    def _on_node_clicked(self, kind: str, item_id: str) -> None:
        # Запоминает выбранный source или target и подсвечивает его effective соседей.
        if kind == "source":
            self._selected_source_id = str(item_id)
        else:
            self._selected_target_id = str(item_id)
        self._update_selection_visuals()

    def _on_edge_clicked(self, source_unit_id: str, target_fragment_id: str) -> None:
        # Выбирает exact пару концов кликнутой связи для последующего review action.
        self._selected_source_id = str(source_unit_id)
        self._selected_target_id = str(target_fragment_id)
        self._update_selection_visuals()

    def _effective_edge_keys(self) -> set[tuple[str, str]]:
        # Возвращает множество текущих effective связей для O(1) проверки pair-state.
        return {
            (str(edge.get("source_unit_id") or ""), str(edge.get("target_fragment_id") or ""))
            for edge in self._snapshot.get("effective_edges", [])
        }

    def _machine_edge_keys(self) -> set[tuple[str, str]]:
        # Возвращает immutable machine graph одной revision для reset и диагностического статуса.
        return {
            (str(edge.get("source_unit_id") or ""), str(edge.get("target_fragment_id") or ""))
            for edge in self._snapshot.get("machine_edges", [])
        }

    def _update_selection_visuals(self) -> None:
        # Подсвечивает выбранные узлы, их соседей и exact выбранную связь без изменения graph-state.
        effective = self._effective_edge_keys()
        connected_targets = {
            target_id for source_id, target_id in effective if source_id == self._selected_source_id
        }
        connected_sources = {
            source_id for source_id, target_id in effective if target_id == self._selected_target_id
        }
        for source_id, item in self._source_items.items():
            item.set_visual_state(
                selected=source_id == self._selected_source_id,
                connected=source_id in connected_sources,
                issue_level=self._node_issue_level("source", source_id),
            )
        for target_id, item in self._target_items.items():
            item.set_visual_state(
                selected=target_id == self._selected_target_id,
                connected=target_id in connected_targets,
                issue_level=self._node_issue_level("target", target_id),
            )
        for key, item in self._edge_items.items():
            selected = bool(
                self._selected_source_id and self._selected_target_id
                and key == (self._selected_source_id, self._selected_target_id)
            )
            if not selected and self._selected_source_id and not self._selected_target_id:
                selected = key[0] == self._selected_source_id
            if not selected and self._selected_target_id and not self._selected_source_id:
                selected = key[1] == self._selected_target_id
            item.set_visual_state(selected=selected)
        self._refresh_controls()

    def _node_issue_level(self, kind: str, item_id: str) -> str:
        # Возвращает максимальную severity term-QC для одной source/target карточки.
        issue_key = "source_unit_ids" if kind == "source" else "target_fragment_ids"
        level = ""
        for issue in self._term_issues:
            if str(item_id) not in {str(value) for value in issue.get(issue_key, [])}:
                continue
            if issue.get("severity") == "error":
                return "error"
            level = "warning"
        return level

    def _clear_term_qc(self) -> None:
        # Очищает вычисленные term-QC findings и блокирует memory actions без candidate issue.
        if hasattr(self, "term_issue_list"):
            self.term_issue_list.clear()
        if hasattr(self, "term_qc_label"):
            self.term_qc_label.setText("Терминологический QC: —")
        self._term_qc = {}
        self._term_issues = []
        self._selected_term_issue = None
        self._selected_term_issue_index = -1
        self._term_issue_row_by_index = {}
        if hasattr(self, "term_accept_button"):
            self._refresh_term_controls()

    def _refresh_term_qc(self) -> None:
        # Пересчитывает alignment-aware glossary QC для текущей revision и project-local term memory.
        if self._revision_id <= 0:
            self._clear_term_qc()
            return
        glossary = list(self._glossary_provider() or []) if callable(self._glossary_provider) else []
        try:
            result = self._quality_store.build_alignment_term_qc(self._revision_id, glossary)
        except (KeyError, RuntimeError, ValueError) as exc:
            self._clear_term_qc()
            self.term_qc_label.setText(f"Терминологический QC недоступен: {exc}")
            return
        self._term_qc = result
        self._term_issues = list(result.get("issues") or [])
        self._selected_term_issue = None
        self._selected_term_issue_index = -1
        self.term_issue_list.clear()
        self._term_issue_row_by_index = {}
        grouped: dict[tuple[str, str, str, str, str, str], list[int]] = {}
        for index, issue in enumerate(self._term_issues):
            grouped.setdefault(_term_issue_group_key(issue), []).append(index)
        for row, indices in enumerate(grouped.values()):
            issue = self._term_issues[indices[0]]
            prefix = "⚠" if issue.get("severity") == "warning" else "⛔"
            suffix = f" ×{len(indices)}" if len(indices) > 1 else ""
            item = QListWidgetItem(f"{prefix} {issue.get('message') or issue.get('kind') or 'Проблема'}{suffix}")
            item.setData(Qt.ItemDataRole.UserRole, indices[0])
            item.setToolTip(f"Случаев: {len(indices)}\n{issue}")
            self.term_issue_list.addItem(item)
            for index in indices:
                self._term_issue_row_by_index[index] = row
        summary = result.get("summary") or {}
        total = int(summary.get("total") or 0)
        if total:
            self.term_qc_label.setText(
                f"Терминологический QC: {total} | пропуск: {int(summary.get('missing_term') or 0)} | "
                f"связь: {int(summary.get('wrong_link') or 0)} | лишний: {int(summary.get('unexpected_term') or 0)} | "
                f"форма: {int(summary.get('candidate_form') or 0)}"
            )
        else:
            self.term_qc_label.setText("Терминологический QC: OK")
            self.term_issue_list.addItem("Проблем не обнаружено")
        self._refresh_term_controls()
        self._render_snapshot()

    def _on_term_issue_selected(self, item: QListWidgetItem) -> None:
        # Выбирает problem source/target в graph и активирует memory action только для candidate form.
        index = item.data(Qt.ItemDataRole.UserRole)
        if index is None:
            self._selected_term_issue = None
            self._selected_term_issue_index = -1
            self._refresh_term_controls()
            return
        self._select_term_issue(int(index))

    def _select_term_issue(self, index: int) -> None:
        # Выбирает finding по индексу, подсвечивает его endpoints и прокручивает canvas к проблемной связке.
        if not 0 <= int(index) < len(self._term_issues):
            return
        issue_index = int(index)
        issue = self._term_issues[issue_index]
        self._selected_term_issue = issue
        self._selected_term_issue_index = issue_index
        source_ids = [str(value) for value in issue.get("source_unit_ids", []) if value]
        target_ids = [str(value) for value in issue.get("target_fragment_ids", []) if value]
        self._selected_source_id = source_ids[0] if source_ids and source_ids[0] in self._source_items else ""
        self._selected_target_id = target_ids[0] if target_ids and target_ids[0] in self._target_items else ""
        self.term_issue_list.setCurrentRow(self._term_issue_row_by_index.get(issue_index, -1))
        self._update_selection_visuals()
        self._focus_selected_pair()
        self._refresh_term_controls()

    def _goto_term_issue(self, offset: int) -> None:
        # Переходит по кругу к предыдущей/следующей term-QC проблеме без изменения alignment graph.
        if not self._term_issues:
            return
        current = self._selected_term_issue_index
        next_index = (current + int(offset)) % len(self._term_issues) if current >= 0 else (0 if offset >= 0 else len(self._term_issues) - 1)
        self._select_term_issue(next_index)

    def _focus_selected_pair(self) -> None:
        # Прокручивает graphics view так, чтобы выбранные source/target карточки были видны одновременно.
        items = [
            item for item in (
                self._source_items.get(self._selected_source_id),
                self._target_items.get(self._selected_target_id),
            )
            if item is not None
        ]
        if not items:
            return
        rect = items[0].sceneBoundingRect()
        for item in items[1:]:
            rect = rect.united(item.sceneBoundingRect())
        self.view.ensureVisible(rect.adjusted(-20.0, -24.0, 20.0, 24.0))

    def _refresh_term_controls(self) -> None:
        # Разрешает обучение формы только когда выбран actionable candidate_form finding.
        issue = self._selected_term_issue or {}
        actionable = bool(
            self._revision_id and issue.get("kind") == "candidate_form" and str(issue.get("candidate_form") or "").strip()
        )
        if hasattr(self, "term_accept_button"):
            has_issues = bool(self._revision_id and self._term_issues)
            self.term_accept_button.setEnabled(actionable)
            self.term_reject_button.setEnabled(actionable)
            self.term_prev_button.setEnabled(has_issues)
            self.term_next_button.setEnabled(has_issues)
            self.term_refresh_button.setEnabled(self._revision_id > 0)

    def _learn_selected_term_form(self, accepted: bool) -> None:
        # Сохраняет accept/reject candidate в project-local memory и немедленно повторяет term-QC.
        issue = self._selected_term_issue or {}
        if issue.get("kind") != "candidate_form":
            return
        candidate = str(issue.get("candidate_form") or "").strip()
        if not candidate:
            return
        try:
            self._quality_store.set_project_term_form_decision(
                str(issue.get("source_term") or ""),
                str(issue.get("canonical_target") or ""),
                candidate,
                accepted=bool(accepted),
            )
        except ValueError as exc:
            self.term_qc_label.setText(f"Не удалось сохранить term memory: {exc}")
            return
        self._refresh_term_qc()

    def _refresh_controls(self) -> None:
        # Обновляет доступность кнопок и показывает machine/effective состояние выбранной пары.
        pair_selected = bool(self._revision_id and self._selected_source_id and self._selected_target_id)
        self.link_button.setEnabled(pair_selected)
        self.unlink_button.setEnabled(pair_selected)
        self.reset_button.setEnabled(pair_selected)
        if not self._revision_id:
            return
        source_count = len(self._snapshot.get("source_units", []))
        target_count = len(self._snapshot.get("target_fragments", []))
        edge_count = len(self._snapshot.get("effective_edges", []))
        override_count = len(self._snapshot.get("overrides", []))
        if not pair_selected:
            self.status_label.setText(
                f"Revision {self._revision_id} | source: {source_count} | target: {target_count} | "
                f"связей: {edge_count} | ручных правок: {override_count}. Выберите кусок слева и справа."
            )
            return
        key = (self._selected_source_id, self._selected_target_id)
        machine = key in self._machine_edge_keys()
        effective = key in self._effective_edge_keys()
        self.status_label.setText(
            f"Выбрана пара | machine: {'да' if machine else 'нет'} | effective: {'да' if effective else 'нет'} | "
            f"ручных правок revision: {override_count}"
        )

    def _set_pair_connected(self, connected: bool) -> None:
        # Сохраняет add/remove overlay выбранной пары и немедленно перечитывает effective graph.
        if not (self._revision_id and self._selected_source_id and self._selected_target_id):
            return
        try:
            self._quality_store.set_alignment_review_edge(
                self._revision_id,
                self._selected_source_id,
                self._selected_target_id,
                connected=bool(connected),
            )
        except (KeyError, RuntimeError, ValueError) as exc:
            self.status_label.setText(f"Не удалось изменить связь: {exc}")
            return
        self.load_revision(self._revision_id)

    def _reset_pair_to_machine(self) -> None:
        # Удаляет review-отклонение выбранной пары, возвращая machine decision как effective state.
        if not (self._revision_id and self._selected_source_id and self._selected_target_id):
            return
        machine_connected = (
            self._selected_source_id,
            self._selected_target_id,
        ) in self._machine_edge_keys()
        self._set_pair_connected(machine_connected)
