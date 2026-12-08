from __future__ import annotations
from full_cycle_app.common.performance import profiled_page_goto
def _perf_goto(page, url, *args, **kwargs):
    return profiled_page_goto(page, url, *args, operation="rulate.chapter_sync", **kwargs)
import re
from pathlib import Path
from contextlib import contextmanager
from PyQt6.QtCore import QThread, pyqtSignal
from bs4 import BeautifulSoup
from full_cycle_app.rulate.constants import BASE_URL
from full_cycle_app.browser.profiles import get_shared_profile_dir
from full_cycle_app.browser.runtime import managed_chrome_profile as managed_browser_profile
from full_cycle_app.rulate.chapter_fetch import ReimportChapterFetchFlow
from full_cycle_app.rulate.book_rescue import extract_book_taxonomy, store_book_cover_from_page
from full_cycle_app.rulate.rate_control import RulateAdaptivePacer, RulateRateLimited
from full_cycle_app.rulate.book_snapshot import (
    collect_rulate_book_page_snapshot,
    normalize_rulate_book_snapshot,
)

def _check_rulate_throttle(response) -> None:
    # Keep a throttled/challenge response away from the TOC replacement path.
    status = int(getattr(response, "status", 200) or 200)
    if status in {429, 503}:
        raise RuntimeError(f"Rulate rate limit / недоступность сайта: HTTP {status}")

class RulateChapterSyncWorker(QThread):
    status = pyqtSignal(str)
    progress = pyqtSignal(int)
    completed = pyqtSignal(object)
    failed = pyqtSignal(str)
    def __init__(self, *, project_store, project_id: int, mode: str, parent=None):
        # Сохраняет project-level Rulate sync request для отдельного browser thread.
        super().__init__(parent)
        self._store = project_store
        self._project_id = int(project_id or 0)
        self._mode = str(mode or "toc").strip().lower()
        self._running = True
        # Optional batch-owned Chrome: all stages of a bulk run share one tab.
        self._shared_browser_session = None
        self._rate_pacer: RulateAdaptivePacer | None = None
    def _pacer(self) -> RulateAdaptivePacer:
        if self._rate_pacer is None:
            self._rate_pacer = RulateAdaptivePacer(status=self._log)
        return self._rate_pacer
    def _goto(self, page, url: str, **kwargs):
        # One serialized scheduler for visible TOCs, headless texts and metadata.
        pacer = self._pacer()
        pacer.before_request(check_stop=self._check_running)
        response = _perf_goto(page, url, **kwargs)
        pacer.observe_response(response)
        return response
    @contextmanager
    def _browser(self, profile_dir: Path, account_id: int, *, headless: bool):
        shared = self._shared_browser_session
        if shared is not None:
            # The bulk collector owns a visibility-specific Chrome context.
            # TOC stages remain visible; text and metadata run headless.
            with shared.page(profile_dir, account_id, headless=headless) as pair:
                yield pair
        else:
            # Single-book TOC stays visible without Windows foreground activation.
            with managed_browser_profile(
                profile_dir, account_id, headless=headless,
                background_window=not headless,
            ) as pair:
                yield pair
    def stop(self) -> None:
        # Просит Rulate sync завершиться на ближайшей безопасной границе между страницами.
        self._running = False
    def _check_running(self) -> None:
        # Прерывает текущий шаг cooperative stop без убийства Chrome-профиля.
        if not self._running:
            raise InterruptedError("Rulate sync остановлен пользователем")
    def _log(self, message: str) -> None:
        # Публикует сообщение через Qt signal; MainWindow уже пишет этот signal в stdout, поэтому дубль print здесь не нужен.
        self.status.emit(str(message or ""))
    def _project_context(self) -> tuple[dict, dict, Path]:
        # Проверяет project/account ownership и возвращает shared Chrome profile текущего аккаунта.
        project = self._store.get_project(self._project_id)
        if not project:
            raise ValueError("Rulate-проект не найден")
        account_id = int(project.get("account_id") or 0)
        account = self._store.get_account(account_id)
        if not account:
            raise ValueError("Rulate-аккаунт проекта не найден")
        login = str(account.get("login") or "").strip()
        if not login:
            raise ValueError("У Rulate-аккаунта пустой login")
        profile_dir = get_shared_profile_dir(account_id, login=login)
        return project, account, Path(profile_dir)
    def _collect_toc(self) -> dict:
        # Снимает reusable snapshot страницы книги: TOC, cover и видимое «Состояние перевода».
        project, account, profile_dir = self._project_context()
        book_id = int(project.get("rulate_book_id") or 0)
        if book_id <= 0:
            raise ValueError("У проекта пустой Rulate book id")
        book_url = f"{BASE_URL}/book/{book_id}"
        self._log(f"[RULATE_SYNC] открываю книгу | {book_url}")
        with self._browser(profile_dir, int(account["id"]), headless=False) as (_ctx, page):
            page.set_default_timeout(60_000)
            response = self._goto(page, book_url, wait_until="domcontentloaded", timeout=30_000)
            page.wait_for_timeout(300)
            self._check_running()
            snapshot = collect_rulate_book_page_snapshot(page)
            if not bool(snapshot.get("bookDetected")):
                raise RuntimeError("Не удалось распознать страницу книги Rulate; сохранённый TOC не изменён")
            try:
                if snapshot.get("coverUrl"):
                    if not store_book_cover_from_page(
                        self._store, self._project_id, page, snapshot["coverUrl"],
                        rate_pacer=self._pacer(), check_stop=self._check_running,
                    ):
                        self._log("[RULATE_RESCUE] Не удалось скачать обложку; сохранённый файл не тронут")
            except RulateRateLimited:
                # Site-wide throttle takes priority over cover fallback.
                raise
            except Exception as exc:
                self._log(f"[RULATE_RESCUE] Ошибка обложки (TOC продолжает работу): {exc}")
        chapters, cover_url, site_status, lifecycle_status = normalize_rulate_book_snapshot(snapshot)
        # A partially loaded/limited page must never erase a previously valid TOC.
        if not chapters and self._store.rulate_sync_counts(self._project_id)["total"] > 0:
            raise RuntimeError("Rulate не вернул главы: прежнее оглавление сохранено")
        count = self._store.replace_rulate_chapter_snapshot(
            self._project_id,
            chapters,
            cover_url=cover_url,
            genres=snapshot.get("genres"),
            tags=snapshot.get("tags"),
            site_status=site_status,
            lifecycle_status=lifecycle_status,
            bookmark_count=snapshot.get("bookmarkCount"),
        )
        self.progress.emit(100)
        mapped = lifecycle_status or "без изменения"
        self._log(f"[RULATE_SYNC] TOC сохранён | chapters={count} | site_status={site_status or '—'} | lifecycle={mapped}")
        return {
            "mode": "toc",
            "project_id": self._project_id,
            "chapters": count,
            "cover_url": cover_url,
            "site_status": site_status,
            "lifecycle_status": lifecycle_status or "",
            "bookmark_count": snapshot.get("bookmarkCount"),
        }
    def _collect_metadata(self) -> dict:
        """Refresh genres/tags without rewriting the TOC or downloading chapter texts."""
        project, account, profile_dir = self._project_context()
        book_id = int(project.get("rulate_book_id") or 0)
        if book_id <= 0:
            raise ValueError("У проекта пустой Rulate book id")
        url = f"{BASE_URL}/book/{book_id}"
        self._log(f"[RULATE_METADATA] открываю книгу | {url}")
        with self._browser(profile_dir, int(account["id"]), headless=True) as (_ctx, page):
            page.set_default_timeout(60_000)
            response = self._goto(page, url, wait_until="domcontentloaded", timeout=30_000)
            page.wait_for_timeout(350)
            self._check_running()
            # Parse the already-loaded page only once for genres, tags and bookmarks.
            soup = BeautifulSoup(page.content(), "html.parser")
            taxonomy = extract_book_taxonomy(soup)
            from full_cycle_app.rulate.book_snapshot import extract_rulate_bookmark_count_from_html
            bookmark_count = extract_rulate_bookmark_count_from_html(soup)
        if taxonomy["genres"] is None and taxonomy["tags"] is None and bookmark_count is None:
            raise RuntimeError("Rulate не показал поля жанров/тегов; прежние данные сохранены")
        self._check_running()
        self._store.update_rulate_book_taxonomy(
            self._project_id, genres=taxonomy["genres"], tags=taxonomy["tags"],
            bookmark_count=bookmark_count,
        )
        self.progress.emit(100)
        self._log(
            f"[RULATE_METADATA] сохранено | genres={len(taxonomy['genres'] or []) if taxonomy['genres'] is not None else 'нет поля'}"
            f" | tags={len(taxonomy['tags'] or []) if taxonomy['tags'] is not None else 'нет поля'}"
            f" | закладки={bookmark_count if bookmark_count is not None else 'нет поля'}"
        )
        return {
            "mode": "metadata", "project_id": self._project_id,
            "genres": len(taxonomy["genres"] or []), "tags": len(taxonomy["tags"] or []),
            "genres_verified": taxonomy["genres"] is not None,
            "tags_verified": taxonomy["tags"] is not None,
            "bookmark_count": bookmark_count,
        }
    def _fetch_flow(self) -> ReimportChapterFetchFlow:
        # Возвращает единый existing reimport flow; chapter_sync больше не содержит собственной версии browser-алгоритма.
        return ReimportChapterFetchFlow(
            log_fn=self._log, check_stop=self._check_running, rate_pacer=self._pacer(),
        )
    def _check_auth(self, page) -> None:
        # Compatibility boundary: existing проверяет logout/«Выйти» внутри ReimportChapterFetchFlow.
        self._fetch_flow().check_auth_on_page(page)
    def _open_edit(self, page) -> None:
        # Compatibility boundary для старых тестов: «Редактировать перевод» обрабатывает existing flow.
        self._fetch_flow()._open_edit(page)
    def _switch_to_source_mode(self, page) -> None:
        # Compatibility boundary: existing включает textarea.cke_source собственным proven flow.
        self._fetch_flow()._switch_to_source_mode(page)
    def _collect_visible_fragments(self, page) -> str:
        # Compatibility boundary: existing собирает div.text через _extract_source_html.
        return self._fetch_flow()._extract_source_html(page)
    def _collect_fragments_fast(self, page) -> str:
        # Compatibility boundary: existing использует div.chic-pages a и await fetch(url) для многостраничной главы.
        return self._fetch_flow()._collect_fragments_fast(page)
    def _collect_texts(self) -> dict:
        # Докачивает только отсутствующие/ошибочные Rulate-тексты и пишет результаты в SQLite пакетами.
        _project, account, profile_dir = self._project_context()
        counts = self._store.rulate_sync_counts(self._project_id)
        total = int(counts.get("total") or 0)
        if total <= 0:
            raise ValueError("Сначала синхронизируйте оглавление Rulate")
        chapters = self._store.list_rulate_chapters_pending_text(self._project_id)
        attempted = len(chapters)
        skipped = max(0, total - attempted)
        if skipped:
            self._log(f"[RULATE_SYNC] уже сохранено {skipped}/{total} глав | повторно не скачиваю")
        if attempted <= 0:
            self.progress.emit(100)
            self._log(f"[RULATE_SYNC] тексты уже синхронизированы | {total}/{total}")
            return {
                "mode": "text",
                "project_id": self._project_id,
                "done": 0,
                "failed": 0,
                "attempted": 0,
                "skipped": skipped,
                "total": total,
            }
        done = 0
        failed = 0
        success_buffer: list[tuple[int, str]] = []
        failure_buffer: list[tuple[int, str]] = []
        batch_size = 25
        def flush_results() -> None:
            # Сохраняет накопленные browser results одной транзакцией и сохраняет прогресс даже при cooperative stop.
            if not success_buffer and not failure_buffer:
                return
            self._store.apply_rulate_text_sync_batch(
                self._project_id,
                successes=list(success_buffer),
                failures=list(failure_buffer),
            )
            success_buffer.clear()
            failure_buffer.clear()
        try:
            with self._browser(profile_dir, int(account["id"]), headless=True) as (_ctx, page):
                page.set_default_timeout(60_000)
                fetch_flow = self._fetch_flow()
                # Existing preflight: первую chapter URL открываем до цикла и один раз подтверждаем авторизацию.
                first_url = str(chapters[0].get("chapter_url") or "").strip()
                if not first_url:
                    raise RuntimeError("У первой главы пустой chapter_url")
                self._log("🔐 Проверяю авторизацию...")
                response = self._goto(page, first_url, wait_until="domcontentloaded", timeout=30_000)
                page.wait_for_timeout(500)
                self._check_running()
                fetch_flow.check_auth_on_page(page)
                for index, chapter in enumerate(chapters, start=1):
                    self._check_running()
                    chapter_id = int(chapter.get("rulate_chapter_id") or 0)
                    chapter_url = str(chapter.get("chapter_url") or "").strip()
                    title = str(chapter.get("chapter_title") or chapter_url)
                    try:
                        self._log("")
                        self._log(f"========== [{index}/{attempted}] ==========")
                        self._log(f"🔗 chapter_url={chapter_url}")
                        self._log(f"📖 Открываю: {title or chapter_url}")
                        # Preflight already opened the first chapter. Do not GET it twice.
                        if index > 1:
                            self._goto(page, chapter_url, wait_until="domcontentloaded", timeout=30_000)
                            page.wait_for_timeout(500)
                        self._check_running()
                        html_text = fetch_flow.collect_current_chapter(page)
                        self._check_running()
                        if not html_text.strip():
                            raise RuntimeError("Rulate вернул пустой текст главы")
                        success_buffer.append((chapter_id, html_text))
                        done += 1
                        self._log(f"✅ Глава скачана [{index}/{attempted}]")
                    except InterruptedError:
                        raise
                    except Exception as exc:
                        # A 429/503 is a site-wide throttle, not a malformed
                        # chapter. Abort this pass rather than hammering every
                        # remaining URL and marking unseen chapters as errors.
                        if "Rulate rate limit" in str(exc):
                            raise
                        failed += 1
                        failure_buffer.append((chapter_id, str(exc)))
                        self._log(f"[RULATE_SYNC ERROR] {title} | {exc}")
                    if len(success_buffer) + len(failure_buffer) >= batch_size:
                        flush_results()
                    self.progress.emit(int(index * 100 / max(1, attempted)))
        finally:
            flush_results()
        return {
            "mode": "text",
            "project_id": self._project_id,
            "done": done,
            "failed": failed,
            "attempted": attempted,
            "skipped": skipped,
            "total": total,
        }
    def collect(self) -> dict:
        """Run one collection stage; reused by the sequential bulk worker."""
        if self._mode == "toc":
            return self._collect_toc()
        if self._mode == "text":
            return self._collect_texts()
        if self._mode == "metadata":
            return self._collect_metadata()
        raise ValueError(f"Неизвестный Rulate sync mode: {self._mode}")

    def run(self) -> None:
        # Выполняет выбранный TOC/text/metadata sync и переводит exceptions в terminal signal.
        try:
            result = self.collect()
            self.completed.emit(result)
        except InterruptedError:
            self.completed.emit({"mode": self._mode, "project_id": self._project_id, "stopped": True})
        except Exception as exc:
            self.failed.emit(str(exc))
