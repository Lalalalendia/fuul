from __future__ import annotations

import re
import traceback
from html import unescape
from pathlib import Path

from PyQt6.QtCore import QObject, pyqtSignal, pyqtSlot

from full_cycle_app.sources.china.service import parse_china_text_continuous
from full_cycle_app.sources.parsers.browser_session import SafeManagerExternalChromeSession
from full_cycle_app.sources.china.repository import ChineseProjectsDatabase

from .chapter_pipeline import build_chapter_execution_plan
from .chapter_storage import unpack_page
from .http_transport import BROWSER_FETCH, BROWSER_NAV, HTTP_DIRECT, SourceHttpTransport, fetch_chunk_without_navigation


DEFAULT_CHUNK_COUNT = 10


def parse_result_is_successful(result: dict | None) -> bool:
    """Return True only for a genuinely complete parse result."""
    data = dict(result or {})
    if bool(data.get("stopped")) or bool(data.get("blocked")):
        return False
    if int(data.get("error_count") or 0) > 0:
        return False
    if bool(data.get("chunked")):
        completed = int(data.get("completed_chunks") or 0)
        total = int(data.get("chunk_count") or 0)
        if completed <= 0:
            return False
        if total > 0 and completed < total:
            return False
    return True


def split_entries_into_chunks(entries: list[dict], chunk_count: int = DEFAULT_CHUNK_COUNT) -> list[list[dict]]:
    """Split a selected TOC range into ordered, near-equal contiguous chunks."""
    items = [dict(item) for item in entries]
    if not items:
        return []
    count = max(1, min(int(chunk_count or DEFAULT_CHUNK_COUNT), len(items)))
    base, extra = divmod(len(items), count)
    chunks: list[list[dict]] = []
    cursor = 0
    for chunk_index in range(count):
        size = base + (1 if chunk_index < extra else 0)
        chunks.append(items[cursor : cursor + size])
        cursor += size
    return chunks


def _normalize_page_text(page_block: str) -> str:
    parsed = unpack_page(page_block)
    if str(parsed.get("status") or "") != "saved":
        return ""
    text = unescape(str(parsed.get("text") or "")).lower().replace("\u3000", " ")
    text = re.sub(r"\s+", "", text)
    text = re.sub(r"[\W_]+", "", text, flags=re.UNICODE)
    return text.strip()


def _last_saved_page_norm(pages: list[str]) -> str:
    for block in reversed(pages):
        norm = _normalize_page_text(block)
        if norm:
            return norm
    return ""


def _drop_cross_chunk_duplicates(previous_norm: str, pages: list[str]) -> tuple[list[str], int]:
    """Preserve adjacent-duplicate semantics at a chunk boundary."""
    anchor = str(previous_norm or "")
    if not anchor:
        return list(pages), 0
    out: list[str] = []
    removed = 0
    boundary_open = True
    for block in pages:
        norm = _normalize_page_text(block)
        if not norm:
            out.append(block)
            continue
        if boundary_open and norm == anchor:
            removed += 1
            continue
        out.append(block)
        boundary_open = False
        anchor = norm
    return out, removed



class ChunkedChinaBookTextParseWorker(QObject):
    """Run the legacy parser on ordered windows so early gaps are retried early."""

    log = pyqtSignal(str)
    progress = pyqtSignal(int)
    chunk_finished = pyqtSignal(object)
    busy = pyqtSignal(bool)
    finished = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(
        self,
        db_path: str | Path,
        *,
        book_id: int,
        profile_dir: str,
        fetch_mode: str = "http_first",
        chrome_exe: str = "",
        sel=None,
        start_chapter_index: int = 1,
        end_chapter_index: int | None = None,
        chunk_count: int = DEFAULT_CHUNK_COUNT,
        toc_entries: list[dict] | None = None,
        parent=None,
    ):
        # Настраивает HTTP-first chunk parser с ленивым Chrome fallback и прежними range semantics.
        super().__init__(parent)
        self.db_path = str(db_path)
        self.book_id = int(book_id or 0)
        self.toc_entries = [dict(entry) for entry in toc_entries] if toc_entries is not None else None
        self.profile_dir = str(profile_dir or "").strip()
        self.fetch_mode = str(fetch_mode or "http_first").strip().lower() or "http_first"
        self.chrome_exe = str(chrome_exe or "").strip()
        self.sel = sel
        self.start_chapter_index = max(1, int(start_chapter_index or 1))
        self.end_chapter_index = None if end_chapter_index is None else max(1, int(end_chapter_index))
        self.chunk_count = max(1, int(chunk_count or DEFAULT_CHUNK_COUNT))
        self._stop = False
        self._active_external_session: SafeManagerExternalChromeSession | None = None

    def stop(self) -> None:
        self._stop = True
        ext = self._active_external_session
        if ext is not None:
            ext.terminate_browser_process()
        self._log("[CHINA_PARSE][CHUNK] stop requested")

    def _log(self, text: str) -> None:
        # MainWindow._append_log is the single console sink. Printing here as well
        # duplicated every CHINA_PARSE line once the signal reached the UI.
        self.log.emit(str(text or ""))

    @pyqtSlot()
    def run(self) -> None:
        # Собирает каждый chunk через HTTP_DIRECT, затем BROWSER_FETCH и только потом existing BROWSER_NAV.
        db: ChineseProjectsDatabase | None = None
        ext: SafeManagerExternalChromeSession | None = None
        http_transport: SourceHttpTransport | None = None
        try:
            if self.book_id <= 0:
                raise RuntimeError("book_id is empty")
            if not self.profile_dir:
                raise RuntimeError("profile_dir is empty")

            if self.toc_entries is not None:
                all_entries = self.toc_entries
            else:
                db = ChineseProjectsDatabase(self.db_path)
                all_entries = db.get_book_toc_entries(self.book_id)
            entries = [
                dict(entry)
                for entry in all_entries
                if int(entry.get("chapter_index") or 0) >= self.start_chapter_index
                and (
                    self.end_chapter_index is None
                    or int(entry.get("chapter_index") or 0) <= self.end_chapter_index
                )
            ]
            if not entries:
                raise RuntimeError(
                    f"No chapters in range {self.start_chapter_index}-{self.end_chapter_index}"
                )

            chunks = split_entries_into_chunks(entries, self.chunk_count)
            total_chunks = len(chunks)
            first_url = str(entries[0].get("chapter_url") or "about:blank")
            self._log(
                f"[CHINA_PARSE][CHUNK] start | selected={len(entries)} | "
                f"chunks={total_chunks} | range={self.start_chapter_index}-{self.end_chapter_index}"
            )

            try:
                http_transport = SourceHttpTransport(log_fn=self._log)
            except TypeError:
                # Compatibility with lightweight test transports that expose only a no-arg constructor.
                http_transport = SourceHttpTransport()
                if hasattr(http_transport, "_log_fn"):
                    http_transport._log_fn = self._log
            set_stop_flag = getattr(http_transport, "set_stop_flag", None)
            if callable(set_stop_flag):
                set_stop_flag(lambda: self._stop)

            def ensure_external_session() -> SafeManagerExternalChromeSession:
                # Лениво запускает Chrome только если HTTP_DIRECT/BROWSER_FETCH не смогли собрать текущий chunk.
                nonlocal ext
                if ext is not None:
                    return ext
                ext = SafeManagerExternalChromeSession(
                    chrome_exe=self.chrome_exe,
                    user_data_dir=self.profile_dir,
                    start_url=first_url,
                    keep_browser_open=False,
                )
                self._active_external_session = ext
                ext.start(ui_log_fn=self._log)
                self._log("[CHINA_PARSE][TRANSPORT] Chrome started after HTTP_DIRECT fallback")
                return ext

            aggregate_pages: list[str] = []
            aggregate_error_count = 0
            aggregate_skipped_duplicates = 0
            aggregate_removed_duplicates = 0
            completed_chunks = 0
            stopped_by_user = False
            blocked_by_errors = False
            previous_saved_norm = ""
            current_progress = 0
            self.progress.emit(0)

            for chunk_no, chunk_entries in enumerate(chunks, start=1):
                if self._stop:
                    stopped_by_user = True
                    break

                start_index = int(chunk_entries[0].get("chapter_index") or 0)
                end_index = int(chunk_entries[-1].get("chapter_index") or 0)
                target_progress = int(round(chunk_no * 100 / max(1, total_chunks)))
                self._log(
                    f"[CHINA_PARSE][CHUNK] begin {chunk_no}/{total_chunks} | "
                    f"chapters={start_index}-{end_index} | target_progress={target_progress}%"
                )

                chunk_result: dict | None = None
                pages: list[str] = []
                chunk_url = str(chunk_entries[0].get("chapter_url") or first_url)
                requested_mode = "external_chrome" if self.fetch_mode == "external_chrome" else "auto"
                plan = build_chapter_execution_plan(chunk_url, self.sel, requested_mode=requested_mode)
                transport_order = plan.transport_order
                transport_mode = transport_order[0]
                last_transport_error: Exception | None = None

                self._log(
                    f"[CHINA_PARSE][TRANSPORT] plan domain={plan.site.domain or '-'} "
                    f"order={' -> '.join(transport_order)} "
                    f"content={plan.selectors.content_css} max_pages={plan.selectors.max_pages}"
                )

                for candidate_mode in transport_order:
                    if self._stop:
                        stopped_by_user = True
                        break
                    transport_mode = candidate_mode
                    try:
                        if candidate_mode == HTTP_DIRECT:
                            pages, transport_removed = fetch_chunk_without_navigation(
                                chunk_entries,
                                selectors=plan.selectors,
                                mode=HTTP_DIRECT,
                                http_transport=http_transport,
                                external_session=None,
                                timeout_sec=plan.http_timeout_sec,
                                log_fn=self._log,
                                stop_flag=lambda: self._stop,
                            )
                            chunk_result = {
                                "pages": pages,
                                "error_count": 0,
                                "stopped": False,
                                "removed_adjacent_duplicate_count": transport_removed,
                                "skipped_duplicate_count": 0,
                            }
                        elif candidate_mode == BROWSER_FETCH:
                            browser_session = ensure_external_session()
                            pages, transport_removed = fetch_chunk_without_navigation(
                                chunk_entries,
                                selectors=plan.selectors,
                                mode=BROWSER_FETCH,
                                http_transport=http_transport,
                                external_session=browser_session,
                                timeout_sec=plan.http_timeout_sec,
                                log_fn=self._log,
                                stop_flag=lambda: self._stop,
                            )
                            chunk_result = {
                                "pages": pages,
                                "error_count": 0,
                                "stopped": False,
                                "removed_adjacent_duplicate_count": transport_removed,
                                "skipped_duplicate_count": 0,
                            }
                        elif candidate_mode == BROWSER_NAV:
                            browser_session = ensure_external_session()
                            chunk_result = parse_china_text_continuous(
                                entries=chunk_entries,
                                selectors=plan.selectors,
                                external_session=browser_session,
                                stop_flag=lambda: self._stop,
                                log_fn=self._log,
                                progress_fn=None,
                            )
                        else:
                            raise ValueError(f"Unsupported chapter transport: {candidate_mode}")

                        if self._stop:
                            stopped_by_user = True
                            chunk_result["stopped"] = True
                            self._log(
                                f"[CHINA_PARSE][TRANSPORT] {candidate_mode} stopped | "
                                f"chapters={start_index}-{end_index} | pages={len(pages)}"
                            )
                            break
                        self._log(
                            f"[CHINA_PARSE][TRANSPORT] {candidate_mode} | "
                            f"chapters={start_index}-{end_index}"
                        )
                        break
                    except Exception as exc:
                        last_transport_error = exc
                        if self._stop:
                            stopped_by_user = True
                            chunk_result = {
                                "pages": pages,
                                "error_count": 0,
                                "stopped": True,
                                "removed_adjacent_duplicate_count": 0,
                                "skipped_duplicate_count": 0,
                            }
                            break
                        self._log(
                            f"[CHINA_PARSE][TRANSPORT] {candidate_mode} fallback | {exc}"
                        )
                        chunk_result = None

                if chunk_result is None:
                    if stopped_by_user or self._stop:
                        chunk_result = {"pages": [], "error_count": 0, "stopped": True}
                    else:
                        raise RuntimeError(
                            f"All chapter transports failed for {plan.site.domain or chunk_url}: "
                            f"{last_transport_error}"
                        )
                pages = [
                    str(value or "")
                    for value in list(chunk_result.get("pages") or [])
                    if str(value or "")
                ]
                pages, boundary_removed = _drop_cross_chunk_duplicates(previous_saved_norm, pages)
                if boundary_removed:
                    self._log(
                        f"[CHINA_PARSE][CHUNK] boundary duplicates removed={boundary_removed} | "
                        f"chunk={chunk_no}/{total_chunks}"
                    )
                next_norm = _last_saved_page_norm(pages)
                if next_norm:
                    previous_saved_norm = next_norm

                chunk_stopped = bool(chunk_result.get("stopped")) or self._stop
                chunk_errors = int(chunk_result.get("error_count") or 0)
                # Sparse chapter failures (including Cloudflare on one URL) do not
                # block the dense book walk. They are saved as error rows and the
                # worker continues with later chunks. ``blocked`` is reserved for
                # an explicit transport/session-level stop reported by the parser.
                chunk_blocked = bool(chunk_result.get("blocked")) and not chunk_stopped
                aggregate_error_count += chunk_errors
                aggregate_skipped_duplicates += int(chunk_result.get("skipped_duplicate_count") or 0)
                aggregate_removed_duplicates += int(chunk_result.get("removed_adjacent_duplicate_count") or 0)
                aggregate_removed_duplicates += boundary_removed
                aggregate_pages.extend(pages)

                if not chunk_stopped and not chunk_blocked:
                    completed_chunks = chunk_no
                    current_progress = target_progress
                    self.progress.emit(current_progress)

                chunk_payload = {
                    "chunked": True,
                    "chunk_number": chunk_no,
                    "chunk_count": total_chunks,
                    "completed": not chunk_stopped and not chunk_blocked,
                    "blocked": chunk_blocked,
                    "progress": current_progress,
                    "target_progress": target_progress,
                    "start_chapter_index": start_index,
                    "end_chapter_index": end_index,
                    "chapter_indexes": [int(item.get("chapter_index") or 0) for item in chunk_entries],
                    "pages": pages,
                    "text_len": sum(len(page) for page in pages),
                    "error_count": chunk_errors,
                    "stopped": chunk_stopped,
                    "transport_mode": transport_mode,
                }
                self.chunk_finished.emit(chunk_payload)

                self._log(
                    f"[CHINA_PARSE][CHUNK] end {chunk_no}/{total_chunks} | "
                    f"progress={current_progress}% | pages={len(pages)} | errors={chunk_errors}"
                )

                if chunk_stopped:
                    stopped_by_user = True
                    break
                if chunk_blocked:
                    blocked_by_errors = True
                    self._log(
                        f"[CHINA_PARSE][CHUNK] transport blocked {chunk_no}/{total_chunks} | "
                        f"errors={chunk_errors} | progress={current_progress}% | stop before later chunks"
                    )
                    break
                if chunk_errors:
                    self._log(
                        f"[CHINA_PARSE][CHUNK] soft errors {chunk_no}/{total_chunks} | "
                        f"errors={chunk_errors} | continue with later chunks"
                    )

            text = "".join(aggregate_pages)
            result = {
                "title": "",
                "pages": aggregate_pages,
                "text": text,
                "text_len": len(text),
                "error_count": aggregate_error_count,
                "stopped": stopped_by_user,
                "blocked": blocked_by_errors,
                "skipped_duplicate_count": aggregate_skipped_duplicates,
                "removed_adjacent_duplicate_count": aggregate_removed_duplicates,
                "chunked": True,
                "chunk_count": total_chunks,
                "completed_chunks": completed_chunks,
                "progress": current_progress,
                "selected_count": len(entries),
                "browser_started": ext is not None,
            }
            self._log(
                f"[CHINA_PARSE][CHUNK] finished | completed_chunks={completed_chunks}/{total_chunks} | "
                f"progress={current_progress}% | pages={len(aggregate_pages)} | "
                f"errors={aggregate_error_count} | stopped={stopped_by_user} | blocked={blocked_by_errors}"
            )
            self.finished.emit(result)
        except Exception:
            self.failed.emit(traceback.format_exc())
        finally:
            try:
                if ext is not None:
                    ext.close()
            except Exception as exc:
                self._log(f"[CHINA_PARSE][CHUNK] ext close error: {exc}")
            self._active_external_session = None
            if http_transport is not None:
                try:
                    http_transport.close()
                except Exception:
                    pass
            try:
                if db is not None:
                    db.close()
            except Exception:
                pass
