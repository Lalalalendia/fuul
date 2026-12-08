from __future__ import annotations

import threading
from typing import Any

from PyQt6.QtCore import QObject, QThread, pyqtSignal
from PyQt6.QtWidgets import QMessageBox

from full_cycle_app.quality.alice_literary import (
    AliceLiteraryClient,
    AliceSelectionRequest,
    alice_provider_status,
    apply_alice_selection_edits,
    build_alice_selection_no_change_retry_prompt,
    build_alice_selection_request,
    parse_alice_selection_response,
)
from full_cycle_app.translation.gemini.api.errors import OperationCancelledError


class _AliceSelectionWorker(QObject):
    finished = pyqtSignal(object)
    failed = pyqtSignal(str)
    log = pyqtSignal(str)

    def __init__(self, request: AliceSelectionRequest, *, chapter_label: str) -> None:
        super().__init__()
        self.request = request
        self.chapter_label = str(chapter_label or "")
        self._stop_event = threading.Event()
        self._client: AliceLiteraryClient | None = None

    def request_stop(self) -> None:
        self._stop_event.set()
        if self._client is not None:
            self._client.request_stop()

    def run(self) -> None:
        try:
            self.log.emit(
                f"Alice: подготовка выделения | segments={len(list(self.request.payload.get('selections') or []))} "
                f"| fragment_candidates={len(list(self.request.payload.get('fragment_candidates') or []))} "
                f"| mode={self.request.payload.get('selection_mode') or 'legacy'}"
            )
            self._client = AliceLiteraryClient(stop_event=self._stop_event, log_fn=self.log.emit)
            self._client.begin_chapter()
            try:
                self.log.emit("Alice: отправка выделенного фрагмента; ожидаю ответ")
                raw = self._client.call(
                    self.request.prompt,
                    label=f"[ALICE SELECTION] {self.chapter_label}",
                )
                preview = str(raw).replace("\r", "\\r").replace("\n", "\\n")[:420]
                self.log.emit(f"Alice: raw response preview={preview}")
                self.log.emit(f"Alice: ответ получен, chars={len(raw)}; проверяю safe-gates")
                result = parse_alice_selection_response(raw, self.request.payload)
                if bool(result.get("no_change")):
                    retry_prompt = build_alice_selection_no_change_retry_prompt(self.request.payload)
                    if retry_prompt:
                        self.log.emit(
                            "Alice: пустой changes конфликтует с deterministic fragment-candidates; "
                            "делаю один targeted re-check"
                        )
                        retry_raw = self._client.call(
                            retry_prompt,
                            label=f"[ALICE SELECTION RETRY] {self.chapter_label}",
                        )
                        retry_preview = str(retry_raw).replace("\r", "\\r").replace("\n", "\\n")[:420]
                        self.log.emit(f"Alice: retry raw response preview={retry_preview}")
                        retry_result = parse_alice_selection_response(retry_raw, self.request.payload)
                        retry_result["retried_after_no_change"] = True
                        retry_result["first_no_change_reason"] = str(result.get("no_change_reason") or "")
                        result = retry_result
                result["request_payload"] = dict(self.request.payload)
                self.finished.emit(result)
            finally:
                self._client.end_chapter()
        except OperationCancelledError:
            self.finished.emit({"cancelled": True})
        except Exception as exc:
            self.failed.emit(f"{type(exc).__name__}: {exc}")
        finally:
            if self._client is not None:
                self._client.close()
                self._client = None


class AliceSelectionEditorActions:
    def _alice_selection_editor(self):
        index = int(self.editor_tabs.currentIndex())
        if index == 0:
            self._materialize_editor_tab(0)
            return self.preview_edit
        if index == 1:
            self._materialize_editor_tab(1)
            return self.rich_edit
        return None

    def _alice_selected_text(self) -> str:
        editor = self._alice_selection_editor()
        if editor is None:
            return ""
        cursor = editor.textCursor()
        if not cursor.hasSelection():
            return ""
        return (
            cursor.selectedText()
            .replace("\u2029", "\n")
            .replace("\u2028", "\n")
            .strip()
        )

    def _set_alice_selection_busy(self, busy: bool) -> None:
        if hasattr(self, "alice_selection_button"):
            self.alice_selection_button.setEnabled(not busy)
        if hasattr(self, "alice_selection_stop_button"):
            self.alice_selection_stop_button.setEnabled(busy)

    def _alice_project_log(self, text: str) -> None:
        signal = getattr(self, "project_log_requested", None)
        if signal is None:
            return
        try:
            signal.emit(f"[ALICE][EDITOR] project={self._project_id} chapter={self._current_chapter_index} | {str(text)}")
        except Exception:
            pass

    def _start_alice_selection_edit(self) -> None:
        if getattr(self, "_alice_selection_thread", None) is not None:
            QMessageBox.information(self, "Alice", "Дождитесь завершения текущего Alice-запроса")
            return
        if int(getattr(self, "_current_chapter_index", 0) or 0) <= 0:
            QMessageBox.information(self, "Alice", "Сначала откройте переведённую главу")
            return
        if int(self.editor_tabs.currentIndex()) not in {0, 1}:
            QMessageBox.information(
                self,
                "Alice — выделенный фрагмент",
                "Выделите русский текст во вкладке «Визуальный просмотр» или «Редактор». Код/сопоставление напрямую не отправляются.",
            )
            return
        selected = self._alice_selected_text()
        if not selected:
            QMessageBox.information(
                self,
                "Alice — выделенный фрагмент",
                "Выделите мышью фрагмент русского текста и нажмите «Alice: выделение».",
            )
            return
        status = alice_provider_status()
        if not bool(status.get("available")):
            QMessageBox.warning(self, "Alice", f"Alice Provider недоступен: {status.get('error') or 'unknown error'}")
            return
        try:
            glossary = list(self._store.list_project_glossary(self._project_id) or [])
            request = build_alice_selection_request(
                self._current_html(),
                selected,
                glossary=glossary,
                chapter_label=f"Глава {self._current_chapter_index}",
                context_slots=2,
            )
        except Exception as exc:
            QMessageBox.information(self, "Alice — выделенный фрагмент", str(exc))
            return

        segment_count = len(list(request.payload.get("selections") or []))
        self._alice_project_log(
            f"selection start | chars={len(selected)} | segments={segment_count} | tab={int(self.editor_tabs.currentIndex())}"
        )
        thread = QThread(self)
        worker = _AliceSelectionWorker(request, chapter_label=f"Глава {self._current_chapter_index}")
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.log.connect(self._on_alice_selection_log)
        worker.finished.connect(self._on_alice_selection_finished)
        worker.failed.connect(self._on_alice_selection_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self._on_alice_selection_thread_finished)
        self._alice_selection_thread = thread
        self._alice_selection_worker = worker
        self._set_alice_selection_busy(True)
        self.status_label.setText(
            f"Глава #{self._current_chapter_index} | Alice: отправляю выделение ({len(selected)} симв.)…"
        )
        thread.start()

    def _stop_alice_selection_edit(self) -> None:
        worker = getattr(self, "_alice_selection_worker", None)
        if worker is not None:
            worker.request_stop()
            self._alice_project_log("stop requested")
            self.status_label.setText(f"Глава #{self._current_chapter_index} | Alice: останавливаю после текущего шага…")

    def _on_alice_selection_log(self, text: str) -> None:
        # Последний transport stage виден в status bar и дублируется в технический лог проекта.
        rendered = str(text)
        self.status_label.setText(f"Глава #{self._current_chapter_index} | {rendered}")
        self._alice_project_log(rendered)

    def _on_alice_selection_failed(self, message: str) -> None:
        self.status_label.setText(f"Глава #{self._current_chapter_index} | Alice: ошибка")
        self._alice_project_log(f"ERROR | {str(message)}")
        QMessageBox.warning(self, "Alice — выделенный фрагмент", str(message))

    @staticmethod
    def _alice_preview_text(value: str, limit: int = 600) -> str:
        text = str(value or "")
        if len(text) <= limit:
            return text
        return text[:limit] + "…"

    def _on_alice_selection_finished(self, payload: object) -> None:
        result = dict(payload) if isinstance(payload, dict) else {}
        if result.get("cancelled"):
            self._alice_project_log("cancelled")
            self.status_label.setText(f"Глава #{self._current_chapter_index} | Alice: остановлено")
            return

        proposals = [dict(item) for item in result.get("proposals") or [] if isinstance(item, dict)]
        if not proposals and isinstance(result.get("proposal"), dict):
            proposals = [dict(result["proposal"])]
        safe = [dict(item) for item in result.get("safe_proposals") or [] if isinstance(item, dict)]
        if not safe:
            safe = [item for item in proposals if bool(item.get("safe_to_apply"))]
        rejected = [dict(item) for item in result.get("rejected_changes") or [] if isinstance(item, dict)]

        if not proposals and bool(result.get("no_change")):
            reason = str(result.get("no_change_reason") or "").strip()
            request_payload = result.get("request_payload") if isinstance(result.get("request_payload"), dict) else {}
            candidates = [item for item in request_payload.get("fragment_candidates") or [] if isinstance(item, dict)]
            retry_note = " | retried=1" if bool(result.get("retried_after_no_change")) else ""
            self._alice_project_log(
                f"completed | no changes suggested | fragment_candidates={len(candidates)}{retry_note} | reason={reason or '-'}"
            )
            if candidates:
                text = (
                    "Alice не предложила правок даже после проверки подозрительных границ. "
                    "FullCycle НЕ считает это подтверждением качества: обнаружены признаки возможного искусственного разрыва абзацев."
                )
                if reason:
                    text += f"\n\nОтвет Alice: {reason}"
                QMessageBox.warning(self, "Alice — выделенный фрагмент", text)
                self.status_label.setText(
                    f"Глава #{self._current_chapter_index} | Alice: no-change при {len(candidates)} fragment-candidates"
                )
            else:
                text = "Alice не предложила изменений для выбранного фрагмента."
                if reason:
                    text += f"\n\nПричина: {reason}"
                QMessageBox.information(self, "Alice — выделенный фрагмент", text)
                self.status_label.setText(f"Глава #{self._current_chapter_index} | Alice: изменений не предложено")
            return
        if not safe:
            reasons = ", ".join(str(item.get("reason") or "blocked") for item in rejected[:8]) or "below_safe_threshold"
            self._alice_project_log(f"completed | safe=0 | rejected={len(rejected)} | reasons={reasons}")
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Warning)
            box.setWindowTitle("Alice — предложения заблокированы")
            box.setText("Alice вернула правки, но ни одна не прошла safe-gates.")
            box.setInformativeText(f"rejected={len(rejected)} · {reasons}")
            box.setDetailedText(self._alice_selection_details(proposals, rejected))
            box.exec()
            self.status_label.setText(f"Глава #{self._current_chapter_index} | Alice: безопасных правок нет")
            return

        self._alice_project_log(
            f"completed | segments={int(result.get('selected_segments') or 0)} | proposals={len(proposals)} | safe={len(safe)} | rejected={len(rejected)}"
        )
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("Alice — применить к выделению?")
        box.setText(f"Alice подготовила безопасные правки: {len(safe)}.")
        preview_lines = []
        for proposal in safe[:3]:
            before = self._alice_preview_text(str(proposal.get("selected_text") or ""), 120)
            after = self._alice_preview_text(str(proposal.get("edited_text") or ""), 120)
            preview_lines.append(f"{before}\n→ {after}")
        if len(safe) > 3:
            preview_lines.append(f"… ещё {len(safe) - 3}")
        info = "\n\n".join(preview_lines)
        if rejected:
            info += f"\n\nЗаблокировано safe-gates: {len(rejected)}"
        box.setInformativeText(info)
        box.setDetailedText(self._alice_selection_details(proposals, rejected))
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        if box.exec() != QMessageBox.StandardButton.Yes:
            self._alice_project_log(f"user rejected | safe={len(safe)}")
            self.status_label.setText(f"Глава #{self._current_chapter_index} | Alice: правка отклонена пользователем")
            return
        try:
            edited_html, _edited_text, applied = apply_alice_selection_edits(self._current_html(), safe)
            if applied != len(safe):
                raise ValueError(f"Alice selection edits applied={applied}, expected={len(safe)}")
            self._set_html_everywhere(edited_html)
            self._mark_dirty()
        except Exception as exc:
            self._alice_project_log(f"APPLY ERROR | {type(exc).__name__}: {exc}")
            QMessageBox.warning(self, "Alice — выделенный фрагмент", f"Правка не применена: {type(exc).__name__}: {exc}")
            self.status_label.setText(f"Глава #{self._current_chapter_index} | Alice: current-text gate отклонил правку")
            return
        self._alice_project_log(f"applied locally | edits={applied}; DB unchanged")
        self.status_label.setText(
            f"Глава #{self._current_chapter_index} | Alice: применено {applied} правок локально; нажмите «Сохранить в БД»"
        )

    @staticmethod
    def _alice_selection_details(proposals: list[dict], rejected: list[dict]) -> str:
        lines: list[str] = []
        rejected_by_selection: dict[str, str] = {}
        for item in rejected:
            proposal = item.get("proposal") if isinstance(item.get("proposal"), dict) else {}
            key = str(proposal.get("selection_id") or "")
            if key:
                rejected_by_selection[key] = str(item.get("reason") or "blocked")
        for pos, proposal in enumerate(proposals, 1):
            sid = str(proposal.get("selection_id") or f"#{pos}")
            state = "SAFE" if bool(proposal.get("safe_to_apply")) else f"BLOCKED:{rejected_by_selection.get(sid, 'gate')}"
            lines.extend(
                [
                    f"[{sid}] {state} | {proposal.get('category') or 'EDIT'} | confidence={float(proposal.get('confidence') or 0.0):.2f}",
                    "ДО:",
                    str(proposal.get("selected_text") or ""),
                    "ПОСЛЕ:",
                    str(proposal.get("edited_text") or ""),
                    "ПРИЧИНА:",
                    str(proposal.get("reason") or ""),
                    "",
                ]
            )
        extra = [item for item in rejected if not isinstance(item.get("proposal"), dict)]
        if extra:
            lines.append("НЕПРИВЯЗАННЫЕ/НЕВАЛИДНЫЕ ОТВЕТЫ:")
            lines.extend(str(item) for item in extra)
        return "\n".join(lines).strip()

    def _on_alice_selection_thread_finished(self) -> None:
        thread = getattr(self, "_alice_selection_thread", None)
        self._alice_selection_thread = None
        self._alice_selection_worker = None
        self._set_alice_selection_busy(False)
        if thread is not None:
            thread.deleteLater()
