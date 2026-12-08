from __future__ import annotations

from pathlib import Path
import time

from PyQt6.QtCore import QObject, QThread, pyqtSignal

from full_cycle_app.sources.parsers.engine import SiteSelectors, load_config, selectors_from_config
from full_cycle_app.browser.runtime import normalize_playwright_browser_path

normalize_playwright_browser_path()
from .batch_catalog_worker import SourceCatalogBatchWorker
from full_cycle_app.sources.china.repository import ChineseProjectsDatabase
from full_cycle_app.sources.china.worker import ChinaBookTextParseWorker

from full_cycle_app.common.diagnostics import DiagnosticsStore
from full_cycle_app.common.pipeline import PipelineContext, PipelineStage
from full_cycle_app.common.performance import performance_profiler

from .request import SourceParseRequest
from .site_profiles import get_site_parser_profile
from .site_runtime import get_site_runtime
from .chunked_parse_worker import ChunkedChinaBookTextParseWorker


class SourceParserController(QObject):
    scan_requested = pyqtSignal(object)
    log = pyqtSignal(str)
    progress = pyqtSignal(int)
    busy = pyqtSignal(bool)
    finished = pyqtSignal(object)
    failed = pyqtSignal(str)
    parse_finished = pyqtSignal(object)
    parse_chunk_finished = pyqtSignal(object)
    parse_failed = pyqtSignal(str)

    def __init__(self, *, db_path: str | Path, diagnostics: DiagnosticsStore, parent=None):
        # Создаёт orchestration-обёртку вокруг неизменённых China existing workers.
        super().__init__(parent)
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.diagnostics = diagnostics
        self._context: PipelineContext | None = None
        self._request: SourceParseRequest | None = None
        self._scan_thread: QThread | None = None
        self._scan_worker: SourceCatalogBatchWorker | None = None
        self._parse_thread: QThread | None = None
        self._parse_worker: QObject | None = None
        self._scan_result: dict | None = None
        self._scan_project_result: dict | None = None
        self._scan_error: str | None = None
        self._book_id: int | None = None
        self._toc_entries: list[dict] | None = None
        self._parse_perf_started = 0.0
        self._parse_perf_units = 0

    def start(self, request: SourceParseRequest, context: PipelineContext) -> None:
        # Запускает только catalog scan; подготовленный parse-flow остаётся отключён до следующего шага.
        if self.is_running():
            raise RuntimeError("Source parser уже запущен")
        self._request = request.validate()
        self._context = context
        self._scan_result = None
        self._scan_project_result = None
        self._scan_error = None
        self._book_id = None
        self._toc_entries = None
        self.busy.emit(True)
        self._record("started", "source catalog flow started", details={"source_url": self._request.source_url})
        self._start_scan()


    def start_parse(
        self,
        request: SourceParseRequest,
        context: PipelineContext,
        *,
        book_id: int,
        toc_entries: list[dict] | None = None,
    ) -> None:
        # Запускает отдельный legacy text parse по уже сохранённому TOC без повторного catalog scan.
        if self.is_running():
            raise RuntimeError("Source parser уже запущен")
        validated = request.validate()
        source_book_id = int(book_id or 0)
        if source_book_id <= 0:
            raise ValueError("Некорректный source book ID")
        if toc_entries is None:
            db = ChineseProjectsDatabase(self.db_path)
            try:
                if not db.get_book_by_id(source_book_id):
                    raise ValueError(f"Source book ID {source_book_id} не найден")
                if not db.get_book_toc_entries(source_book_id):
                    raise ValueError(f"Source book ID {source_book_id} не содержит TOC")
            finally:
                db.close()
        elif not toc_entries or any(
            int(row.get("book_id") or 0) != source_book_id for row in toc_entries
        ):
            raise ValueError("Внешнее оглавление пусто или принадлежит другой книге")
        self._toc_entries = [dict(row) for row in toc_entries] if toc_entries is not None else None
        self._request = validated
        self._context = context
        self._book_id = source_book_id
        self._scan_result = None
        self._scan_error = None
        self.busy.emit(True)
        self._record(
            "text_flow_started",
            "source text flow started",
            details={
                "book_id": source_book_id,
                "start_chapter_index": validated.start_chapter_index,
                "end_chapter_index": validated.end_chapter_index,
            },
        )
        self._start_parse()

    def is_running(self) -> bool:
        # Сообщает, выполняется ли сейчас scan или parse worker.
        return bool(
            (self._scan_thread is not None and self._scan_thread.isRunning())
            or (self._parse_thread is not None and self._parse_thread.isRunning())
        )

    def stop(self) -> None:
        # Передаёт остановку активному worker; browser worker дополнительно роняет owned Chrome,
        # чтобы закрытие окна Chrome немедленно разбудило Playwright и не оставило висящий QThread.
        if self._scan_worker is not None:
            stop = getattr(self._scan_worker, "stop", None)
            if callable(stop):
                stop()
        if self._parse_worker is not None:
            stop = getattr(self._parse_worker, "stop", None)
            if callable(stop):
                stop()
        self._record("stop_requested", "source flow stop requested")

    def shutdown(self, timeout_ms: int = 8_000) -> None:
        """Stop source workers and guarantee no QThread survives application shutdown."""
        self.stop()
        for thread in (self._scan_thread, self._parse_thread):
            if thread is None or not thread.isRunning():
                continue
            if thread.wait(max(500, int(timeout_ms or 8_000))):
                continue
            # Browser process has already been terminated by worker.stop(). This is only
            # the final safety net for a Playwright/Qt call that did not unwind itself.
            thread.requestInterruption()
            thread.quit()
            if not thread.wait(1_500):
                thread.terminate()
                thread.wait(2_000)

    def _start_scan(self) -> None:
        # Запускает одиночный каталог через batch worker; site policy selects transport.
        if self._request is None:
            raise RuntimeError("Source request is not initialized")
        payload = self._request.scan_payload()
        self._record("scan_started", "catalog scan started", details={"fetch_mode": "http_first", **payload})
        self._forward_log(f"[SOURCE] catalog start | {self._request.canonical_book_url}")
        project_id = 1
        if self._context is not None and str(self._context.project_id or "").isdigit():
            project_id = max(1, int(self._context.project_id))
        job = {
            "project_id": project_id,
            "source_url": self._request.source_url,
            "domain": self._request.domain,
            "url_template": str(payload.get("url_template") or ""),
            "external_book_id": self._request.external_book_id,
            "timeout_sec": int(self._request.timeout_sec),
            "chrome_exe": self._request.chrome_exe,
            "profile_dir": self._request.profile_dir,
        }

        self._scan_thread = QThread(self)
        self._scan_worker = SourceCatalogBatchWorker(str(self.db_path), jobs=[job])
        self._scan_worker.moveToThread(self._scan_thread)

        self._scan_thread.started.connect(self._scan_worker.run_prepared)
        self._scan_worker.log.connect(self._forward_log)
        self._scan_worker.progress.connect(self.progress)
        self._scan_worker.project_finished.connect(self._on_scan_project_finished)
        self._scan_worker.project_failed.connect(self._on_scan_project_failed)
        self._scan_worker.finished.connect(self._on_scan_finished)
        self._scan_worker.failed.connect(self._on_scan_failed)
        self._scan_worker.finished.connect(self._scan_thread.quit)
        self._scan_worker.failed.connect(self._scan_thread.quit)
        self._scan_thread.finished.connect(self._scan_worker.deleteLater)
        self._scan_thread.finished.connect(self._after_scan_thread_finished)
        self._scan_thread.start()

    def _on_scan_project_finished(self, payload: object) -> None:
        # Сохраняет точный результат создания/обновления книги (включая book_id, domain, external_book_id).
        self._scan_project_result = dict(payload) if isinstance(payload, dict) else {}

    def _on_scan_project_failed(self, payload: object) -> None:
        # Сохраняет детальную ошибку единственной HTTP-first catalog job до завершения batch worker.
        data = dict(payload) if isinstance(payload, dict) else {}
        error = str(data.get("error") or "Source catalog scan failed")
        reason = str(data.get("failure_reason") or data.get("error_code") or "").strip()
        self._scan_error = f"{reason}: {error}" if reason and reason not in error.lower() else error

    def _on_scan_finished(self, result: object) -> None:
        # Запоминает результат legacy scan и ждёт штатного завершения его QThread.
        self._scan_result = dict(result) if isinstance(result, dict) else {"result": result}
        self._record("scan_finished", "legacy scan finished", details=self._scan_result)

    def _on_scan_failed(self, message: str) -> None:
        # Запоминает ошибку legacy scan для завершения source-flow после остановки потока.
        self._scan_error = str(message or "Unknown source scan error")
        self._record("scan_failed", "legacy scan failed", details={"error": self._scan_error})

    def _after_scan_thread_finished(self) -> None:
        # Завершает текущий цикл после сохранения TOC, не запуская подготовленный parse-flow.
        self._disconnect_scan_request()
        self._scan_worker = None
        self._scan_thread = None
        if self._scan_error:
            self._fail(self._scan_error)
            return
        scan_result = self._scan_result or {}
        if bool(scan_result.get("stopped")):
            self._record("stopped", "catalog scan stopped")
            self.failed.emit("Source scan остановлен пользователем")
            self.busy.emit(False)
            return
        if int(scan_result.get("found_count") or 0) <= 0:
            self._fail("Source scan не нашёл книгу")
            return
        try:
            toc_count = self._resolve_book_id()
            self._finish_catalog_cycle(toc_count)
        except Exception as exc:
            self._fail(str(exc))

    def _finish_catalog_cycle(self, toc_count: int) -> None:
        # Эмитит результат первого source-цикла и оставляет parse-flow подготовленным для следующего шага.
        if self._request is None or self._book_id is None:
            raise RuntimeError("Source catalog state is incomplete")
        result = {
            "book_id": self._book_id,
            "domain": self._request.domain,
            "external_book_id": self._request.external_book_id,
            "book_url": self._request.canonical_book_url,
            "toc_count": int(toc_count),
            "scan_result": self._scan_result or {},
            "parse_result": None,
        }
        self._record("completed", "source catalog stored", details=result)
        self._forward_log(f"[SOURCE] catalog finished | book_id={self._book_id} | toc_count={toc_count}")
        self.finished.emit(result)
        self.busy.emit(False)

    def _disconnect_scan_request(self) -> None:
        # Удаляет старое queued-соединение перед следующим возможным source run.
        try:
            self.scan_requested.disconnect()
        except TypeError:
            pass

    def _resolve_book_id(self) -> int:
        # Находит созданную/обновлённую книгу через прямо полученный result либо существующий DB lookup.
        if self._request is None:
            raise RuntimeError("Source request is not initialized")
        db = ChineseProjectsDatabase(self.db_path)
        try:
            book_id = 0
            if self._scan_project_result:
                book_id = int(self._scan_project_result.get("book_id") or 0)

            book = db.get_book_by_id(book_id) if book_id > 0 else None
            if not book:
                book = db.find_book_by_source(self._request.domain, self._request.external_book_id)

            if not book:
                raise RuntimeError(
                    f"После scan книга не найдена в source DB: {self._request.domain}/{self._request.external_book_id}"
                )
            resolved_id = int(book.get("id") or 0)
            if resolved_id <= 0:
                raise RuntimeError("Source DB вернула некорректный book_id")
            toc_count = len(db.get_book_toc_entries(resolved_id))
        finally:
            db.close()
        self._book_id = resolved_id
        if toc_count <= 0:
            raise RuntimeError("Source DB не содержит ссылок глав после catalog scan")
        self._record("toc_ready", "source TOC resolved", details={"book_id": resolved_id, "toc_count": toc_count})
        self._forward_log(f"[SOURCE] TOC ready | book_id={resolved_id} | entries={toc_count}")
        return toc_count


    def _start_parse(self) -> None:
        # Запускает existing text worker с project-wide profile selectors либо старым config fallback.
        if self._request is None or self._book_id is None:
            raise RuntimeError("Source parse state is incomplete")
        site_profile = get_site_parser_profile(self._request.domain)
        selectors = (
            SiteSelectors(**site_profile.chapter_selector_dict())
            if site_profile is not None
            else selectors_from_config(load_config(), self._request.domain)
        )
        self._record(
            "parse_started",
            "legacy text parse started",
            details={
                "book_id": self._book_id,
                "start_chapter_index": self._request.start_chapter_index,
                "end_chapter_index": self._request.end_chapter_index,
                "domain": self._request.domain,
                "site_profile": str(site_profile.name if site_profile is not None else "legacy"),
            },
        )

        self._parse_perf_started = time.perf_counter()
        start_idx = int(self._request.start_chapter_index or 0)
        end_idx = int(self._request.end_chapter_index or 0)
        self._parse_perf_units = max(0, end_idx - start_idx + 1) if end_idx > 0 and start_idx > 0 else 0
        self._parse_thread = QThread(self)
        runtime = get_site_runtime(self._request.domain)
        if runtime.china_manager_exact_text_flow:
            # These related sites use the proven ChinaManager walk literally:
            # one Chrome session, one full pending list, no HTTP/chunk reset, and
            # the original 30-pass pacing/backoff mechanics.
            self._parse_worker = ChinaBookTextParseWorker(
                db_path=str(self.db_path),
                book_id=self._book_id,
                profile_dir=self._request.profile_dir,
                fetch_mode="external_chrome",
                chrome_exe=self._request.chrome_exe,
                sel=selectors,
                start_chapter_index=self._request.start_chapter_index,
                end_chapter_index=self._request.end_chapter_index,
                toc_entries=self._toc_entries,
            )
            self._record(
                "parse_transport_selected",
                "ChinaManager exact browser walk selected",
                details={"domain": runtime.domain, "mode": "china_manager_exact"},
            )
        else:
            worker_kwargs = dict(
                db_path=str(self.db_path),
                book_id=self._book_id,
                profile_dir=self._request.profile_dir,
                chrome_exe=self._request.chrome_exe,
                sel=selectors,
                start_chapter_index=self._request.start_chapter_index,
                end_chapter_index=self._request.end_chapter_index,
                toc_entries=self._toc_entries,
            )
            if runtime.chapter_transport_order() == ("BROWSER_NAV",):
                self._parse_worker = ChunkedChinaBookTextParseWorker(
                    fetch_mode="external_chrome", **worker_kwargs
                )
            else:
                # Preserve HTTP-first for existing sources, but never for FictionZone.
                self._parse_worker = ChunkedChinaBookTextParseWorker(
                    fetch_mode="http_first", **worker_kwargs
                )
        self._parse_worker.moveToThread(self._parse_thread)

        self._parse_thread.started.connect(self._parse_worker.run)
        self._parse_worker.log.connect(self._forward_log)
        self._parse_worker.progress.connect(self.progress)
        chunk_finished = getattr(self._parse_worker, "chunk_finished", None)
        if chunk_finished is not None:
            chunk_finished.connect(self._on_parse_chunk_finished)
        self._parse_worker.finished.connect(self._on_parse_finished)
        self._parse_worker.failed.connect(self._on_parse_failed)
        self._parse_worker.finished.connect(self._parse_thread.quit)
        self._parse_worker.failed.connect(self._parse_thread.quit)
        self._parse_thread.finished.connect(self._parse_worker.deleteLater)
        self._parse_thread.finished.connect(self._after_parse_thread_finished)
        self._parse_thread.start()

    def _on_parse_chunk_finished(self, result: object) -> None:
        chunk = dict(result) if isinstance(result, dict) else {"result": result}
        self._record(
            "parse_chunk_finished",
            "source text chunk finished",
            details={
                "book_id": self._book_id,
                "chunk_number": int(chunk.get("chunk_number") or 0),
                "chunk_count": int(chunk.get("chunk_count") or 0),
                "progress": int(chunk.get("progress") or 0),
                "start_chapter_index": int(chunk.get("start_chapter_index") or 0),
                "end_chapter_index": int(chunk.get("end_chapter_index") or 0),
                "error_count": int(chunk.get("error_count") or 0),
                "stopped": bool(chunk.get("stopped")),
            },
        )
        self.parse_chunk_finished.emit(chunk)

    def _on_parse_finished(self, result: object) -> None:
        # Передаёт наружу неизменённый existing parse-result внутри integration envelope.
        parse_result = result if isinstance(result, dict) else {"result": result}
        if self._parse_perf_started > 0:
            performance_profiler.record(
                "source.parse",
                "china_text_worker",
                duration_ms=(time.perf_counter() - self._parse_perf_started) * 1000.0,
                units=self._parse_perf_units or int(parse_result.get("page_count") or 0),
                details={"errors": int(parse_result.get("error_count") or 0)},
            )
            self._parse_perf_started = 0.0
        self._record(
            "parse_finished",
            "legacy text parse finished",
            details={
                "book_id": self._book_id,
                "text_len": int(parse_result.get("text_len") or 0),
                "error_count": int(parse_result.get("error_count") or 0),
            },
        )
        self.parse_finished.emit(parse_result)

    def _on_parse_failed(self, message: str) -> None:
        # Передаёт ошибку отдельного legacy text parse через dedicated signal.
        text = str(message or "Unknown source parse error")
        if self._parse_perf_started > 0:
            performance_profiler.record(
                "source.parse",
                "china_text_worker",
                duration_ms=(time.perf_counter() - self._parse_perf_started) * 1000.0,
                units=self._parse_perf_units,
                errors=1,
            )
            self._parse_perf_started = 0.0
        self._record("parse_failed", "legacy text parse failed", details={"error": text})
        self.parse_failed.emit(text)

    def _after_parse_thread_finished(self) -> None:
        # Очищает parse QThread и снимает общий busy после штатного завершения worker.
        self._parse_worker = None
        self._parse_thread = None
        self.busy.emit(False)

    def _forward_log(self, message: str) -> None:
        # Дублирует legacy log в UI и общую SQLite-диагностику source stage.
        text = str(message or "")
        self.log.emit(text)
        self._record("log", text)

    def _record(self, status: str, message: str, *, details: dict | None = None) -> None:
        # Пишет source-событие в общий DiagnosticsStore только при активном context.
        if self._context is None:
            return
        self.diagnostics.record(self._context, PipelineStage.SOURCE, status, message, details=details)

    def _fail(self, message: str) -> None:
        # Завершает source-flow единым failure-событием и снимает busy.
        text = str(message or "Unknown source error")
        self._record("failed", "source flow failed", details={"error": text})
        self.failed.emit(text)
        self.busy.emit(False)
