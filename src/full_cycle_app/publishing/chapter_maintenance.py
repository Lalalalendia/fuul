from __future__ import annotations

from full_cycle_app.common.performance import profiled_page_goto

def _perf_goto(page, url, *args, **kwargs):
    return profiled_page_goto(page, url, *args, operation="publisher.chapter_maintenance", **kwargs)

from pathlib import Path
from typing import Any

from PyQt6.QtCore import QObject, QThread, pyqtSignal

from full_cycle_app.rulate.constants import BASE_URL
from full_cycle_app.browser.profiles import ProfileInUseError, get_profile_busy_user_message, get_shared_profile_dir
from full_cycle_app.browser.runtime import managed_chrome_profile as managed_browser_profile
from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.publishing.content import prepare_chapter_for_publish
from full_cycle_app.publishing.chapter_upload import ReimportChapterUploadFlow
from full_cycle_app.advertising.block import build_ad_block
from full_cycle_app.advertising.fragment import upsert_ad_fragment
from full_cycle_app.rulate.book_snapshot import collect_rulate_book_page_snapshot, normalize_rulate_book_snapshot

try:
    from playwright.sync_api import sync_playwright  # noqa: F401
except Exception:  # pragma: no cover
    sync_playwright = None


def _scroll_center(locator) -> None:
    locator.first.evaluate("(el) => el.scrollIntoView({block:'center', inline:'nearest'})")


def _js_click(locator, *, timeout: int = 20_000) -> None:
    locator.first.wait_for(state="attached", timeout=timeout)
    _scroll_center(locator)
    locator.first.evaluate("(el) => el.click()")


class RulateChapterMaintenanceWorker(QThread):
    """One-chapter maintenance using the owning account's persistent profile.

    The old program had a proven reupload flow. This worker ports that flow but
    deliberately keeps deletion single-shot: one user confirmation -> one chapter.
    """

    log = pyqtSignal(str)
    progress = pyqtSignal(int)
    cover_found = pyqtSignal(str)
    chapter_succeeded = pyqtSignal(object)
    chapter_ad_saved = pyqtSignal(object)
    chapter_ad_failed = pyqtSignal(object)
    succeeded = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(
        self,
        *,
        account: dict[str, Any],
        payload: dict[str, Any] | None = None,
        payloads: list[dict[str, Any]] | None = None,
        action: str,
        backup_dir: Path | None = None,
        project_id: int = 0,
        delay_sec: float = 0.0,
        ad_pool: list[dict[str, Any]] | None = None,
        ads_free: bool = False,
        ads_paid: bool = False,
        parent=None,
    ):
        # Создаёт одну browser-сессию для одиночной операции либо последовательной массовой перевыкладки.
        super().__init__(parent)
        self.account = dict(account or {})
        self.payloads = [dict(item) for item in (payloads or []) if isinstance(item, dict)]
        if not self.payloads and isinstance(payload, dict):
            self.payloads = [dict(payload)]
        self.payload = dict(self.payloads[0]) if self.payloads else {}
        self.action = str(action or "").strip().lower()
        self.backup_dir = Path(backup_dir) if backup_dir is not None else None
        self.project_id = int(project_id or 0)
        self.delay_sec = max(0.0, min(60.0, float(delay_sec)))
        self._ad_pool = [dict(item) for item in (ad_pool or []) if isinstance(item, dict)]
        self._ads_free = bool(ads_free)
        self._ads_paid = bool(ads_paid)
        self._running = True
        account_id = int(self.account.get("id") or 0)
        login = str(self.account.get("login") or "")
        self.profile_path = Path(get_shared_profile_dir(account_id, login=login))
        self.profile_path.mkdir(parents=True, exist_ok=True)

    def stop(self) -> None:
        self._running = False

    def _check(self) -> None:
        if not self._running:
            raise InterruptedError("Операция остановлена пользователем")

    def _wait_logged_in(self, page, ctx) -> None:
        _perf_goto(page, BASE_URL + "/", wait_until="domcontentloaded", timeout=30_000)
        if page.locator("a[href*='logout'], a:has-text('Выйти')").count() > 0:
            return
        self.log.emit("[RULATE-MAINT] Не авторизован. Войдите в аккаунт в открытом Chrome…")
        while self._running:
            if page.locator("a[href*='logout'], a:has-text('Выйти')").count() > 0:
                try:
                    ctx.storage_state(path=self.profile_path / "state.json")
                except Exception:
                    pass
                return
            self.msleep(600)
        self._check()

    def _harvest_cover(self, page) -> None:
        book_id = int(self.payload.get("rulate_book_id") or 0)
        if book_id <= 0:
            return
        try:
            _perf_goto(page, f"{BASE_URL}/book/{book_id}", wait_until="domcontentloaded", timeout=30_000)
            snapshot = collect_rulate_book_page_snapshot(page)
            cover = str(snapshot.get("coverUrl") or "").strip()
            if cover:
                self.cover_found.emit(cover)
        except Exception as exc:
            self.log.emit(f"[RULATE-MAINT] Обложку попутно собрать не удалось: {exc}")

    def _translation_payload(self, payload: dict[str, Any]) -> tuple[str, str]:
        # Файловый режим не требует связей source↔Rulate и не меняет локальные переводы.
        if "file_reupload" in payload:
            file_data = dict(payload["file_reupload"])
            html, title = str(file_data.get("html") or "").strip(), str(file_data.get("title") or "").strip()
            if not html or not title:
                raise RuntimeError("Файловая глава без названия или текста")
            return html, title
        # Собирает existing body и новое русское название из локального перевода, а не из старого Rulate snapshot.
        parts = [dict(item) for item in (payload.get("translated_parts") or []) if isinstance(item, dict)]
        if not parts:
            raise RuntimeError("Для этой Rulate-главы нет связанного локального перевода")
        body_parts: list[str] = []
        local_title = ""
        missing: list[int] = []
        for part in parts:
            status = str(part.get("translation_status") or "").strip().lower()
            if status not in {"translated", "edited"} or not str(part.get("translated_text") or "").strip():
                missing.append(int(part.get("chapter_index") or 0))
                continue
            prepared = prepare_chapter_for_publish(part)
            if not local_title:
                local_title = str(prepared.get("title") or "").strip()
            body = str(prepared.get("html") or "").strip()
            if body:
                body_parts.append(body)
        if missing:
            raise RuntimeError("Не все связанные source-главы переведены: " + ", ".join(str(x) for x in missing if x > 0))
        if not body_parts:
            raise RuntimeError("Локальный перевод пуст")
        if not local_title:
            raise RuntimeError("Не удалось определить локальное название переведённой главы")
        return "\n\n".join(body_parts), local_title

    def _reupload(self, page, payload: dict[str, Any], *, position: int = 1, total: int = 1) -> dict[str, Any]:
        # Делегирует одну главу proven existing reimport flow внутри общей browser-сессии batch.
        chapter_url = str(payload.get("chapter_url") or "").rstrip("/")
        html_text, local_title = self._translation_payload(payload)
        rid = int(payload.get("rulate_chapter_id") or 0)
        self.log.emit(f"[RULATE-MAINT] ♻ Перевыкладываю {position}/{total} | id={rid} | {local_title}")
        flow = ReimportChapterUploadFlow(
            log=lambda message: self.log.emit(f"[RULATE-MAINT] {message}"),
            check_stop=self._check,
            goto=lambda browser_page, url, **kwargs: _perf_goto(browser_page, url, **kwargs),
        )
        remote_is_paid = flow.reupload(
            page,
            chapter_url=chapter_url,
            new_title=local_title,
            html_text=html_text,
            chapter_status=str(payload.get("chapter_status") or "3"),
            is_paid=bool(int(payload.get("is_paid") or 0)),
            is_delayed=bool(int(payload.get("is_delayed") or 0)),
            preserve_settings="file_reupload" in payload,
        )
        return {
            "action": "reupload", "rulate_chapter_id": rid, "chapter_title": local_title,
            "chapter_html": html_text, "from_file": "file_reupload" in payload,
            "remote_is_paid": remote_is_paid,
        }

    def _apply_selected_file_ad(self, page, payload: dict[str, Any], result: dict[str, Any]) -> None:
        # The replacement was persisted first; ad failures must not mark the
        # chapter as unpublished or cause its text to be blindly resent.
        if "file_reupload" not in payload or not (self._ads_free or self._ads_paid):
            return
        remote_paid = result.get("remote_is_paid")
        if remote_paid is None:
            is_paid = bool(int(payload.get("is_paid") or 0))
            self.log.emit("[REUPLOAD ADS] Remote paid flag unavailable; using local chapter status")
        else:
            is_paid = bool(remote_paid)
        if not (self._ads_paid if is_paid else self._ads_free):
            return
        chapter_url = str(payload.get("chapter_url") or "").rstrip("/")
        ad_html, chosen = build_ad_block(self._ad_pool, seed_text=chapter_url, limit=4)
        if not ad_html:
            self.log.emit("[REUPLOAD ADS] Skipped: no eligible advertised books with covers")
            return
        self._check()
        try:
            action = upsert_ad_fragment(page, ad_html, ensure_running=self._check)
        except InterruptedError:
            raise
        except Exception as exc:
            self.chapter_ad_failed.emit({
                "rulate_chapter_id": int(payload.get("rulate_chapter_id") or 0),
                "chapter_url": chapter_url, "error": str(exc),
            })
            self.log.emit(f"[REUPLOAD ADS] Failed to update ad: {exc}")
            # Further requests during a server rate-limit risk account blocking.
            if "429" in str(exc) or "too many requests" in str(exc).casefold():
                raise RuntimeError("HTTP 429 during ad update; remaining reuploads stopped") from exc
            return
        self.chapter_ad_saved.emit({
            "rulate_chapter_id": int(payload.get("rulate_chapter_id") or 0),
            "chapter_url": chapter_url, "ad_html": ad_html,
            "chosen_projects": [dict(item) for item in chosen], "action": action,
        })
        self.log.emit(f"[REUPLOAD ADS] {action} | id={result['rulate_chapter_id']} | books={len(chosen)}")

    def _wait_between_chapters(self) -> None:
        # A cancellable delay avoids hammering Rulate when replacing many chapters.
        remaining_ms = round(self.delay_sec * 1000)
        if remaining_ms <= 0:
            return
        self.log.emit(f"[RULATE-MAINT] Пауза между главами: {self.delay_sec:.1f} с")
        while remaining_ms > 0:
            self._check()
            interval = min(100, remaining_ms)
            self.msleep(interval)
            remaining_ms -= interval
        self._check()

    def _reupload_many(self, page) -> dict[str, Any]:
        # Перевыкладывает выбранные главы последовательно в одном Chrome и сохраняет частичные успехи поштучно.
        total = len(self.payloads)
        if total <= 0:
            raise RuntimeError("Не выбраны главы для перевыкладки")
        succeeded_ids: list[int] = []
        failures: list[dict[str, Any]] = []
        for position, payload in enumerate(self.payloads, start=1):
            self._check()
            if position > 1:
                self._wait_between_chapters()
            rid = int(payload.get("rulate_chapter_id") or 0)
            try:
                result = self._reupload(page, payload, position=position, total=total)
            except InterruptedError:
                raise
            except Exception as exc:
                if total == 1:
                    raise
                failures.append({"rulate_chapter_id": rid, "error": str(exc)})
                self.log.emit(f"[RULATE-MAINT] ❌ {position}/{total} | id={rid} | {exc}")
            else:
                succeeded_ids.append(rid)
                self.chapter_succeeded.emit(result)
                if "file_reupload" in payload:
                    self._apply_selected_file_ad(page, payload, result)
                self.log.emit(f"[RULATE-MAINT] ✅ {position}/{total} | id={rid}")
            self.progress.emit(20 + int(80 * position / total))
        return {
            "action": "reupload",
            "rulate_chapter_ids": succeeded_ids,
            "failed_chapters": failures,
            "total": total,
        }

    def _delete(self, page) -> dict[str, Any]:
        chapter_url = str(self.payload.get("chapter_url") or "").rstrip("/")
        rid = int(self.payload.get("rulate_chapter_id") or 0)
        book_id = int(self.payload.get("rulate_book_id") or 0)
        self.log.emit(f"[RULATE-MAINT] 🗑 Удаляю одну главу | id={rid}")
        _perf_goto(page, chapter_url, wait_until="domcontentloaded", timeout=30_000)
        self._check()

        delete_btn = None
        selectors = (
            "div.tools a.delete[title*='Удал']",
            "div.tools a.delete",
            "td.t div.tools a[title*='Удал']",
        )
        for selector in selectors:
            candidate = page.locator(selector).first
            try:
                if candidate.count() > 0 and candidate.is_visible():
                    delete_btn = candidate
                    break
            except Exception:
                continue
        if delete_btn is None:
            raise RuntimeError("На странице главы не найдена кнопка удаления")

        try:
            page.once("dialog", lambda dialog: dialog.accept())
        except Exception:
            pass
        _js_click(delete_btn)
        page.wait_for_timeout(500)

        # Some Rulate layouts use a confirmation page after the delete link.
        confirm_candidates = (
            page.locator("button:has-text('Удалить')").first,
            page.locator("input[type='submit'][value*='Удал']").first,
            page.locator("button.btn-danger").first,
        )
        for button in confirm_candidates:
            try:
                if button.count() > 0 and button.is_visible():
                    _js_click(button)
                    page.wait_for_timeout(500)
                    break
            except Exception:
                continue

        if book_id <= 0:
            raise RuntimeError("Не могу подтвердить удаление: пустой ID книги")
        book_url = f"{BASE_URL}/book/{book_id}"
        _perf_goto(page, book_url, wait_until="domcontentloaded", timeout=30_000)
        snapshot = collect_rulate_book_page_snapshot(page)
        chapters, cover, _site_status, _lifecycle = normalize_rulate_book_snapshot(snapshot)
        if cover:
            self.cover_found.emit(cover)
        if any(int(item.get("rulate_chapter_id") or 0) == rid for item in chapters):
            raise RuntimeError("Rulate всё ещё показывает удаляемую главу в оглавлении")
        return {"action": "delete", "rulate_chapter_id": rid}

    def run(self) -> None:
        # Держит одну browser-сессию на весь reupload batch и выполняет выбранные главы последовательно.
        if sync_playwright is None:
            self.failed.emit("Playwright не доступен")
            return
        account_id = int(self.account.get("id") or 0)
        try:
            if self.backup_dir is not None:
                # Fail closed: no overwrite on Rulate without writing a local recovery snapshot first.
                from full_cycle_app.publishing.file_reupload import save_reupload_backup
                self._check()
                location = save_reupload_backup(self.backup_dir, self.project_id, self.payloads)
                self.log.emit(f"[RULATE-MAINT] Снимок предыдущих глав сохранён: {location}")
            with managed_browser_profile(self.profile_path, account_id, headless=False) as (ctx, page):
                page.set_default_timeout(60_000)
                self._wait_logged_in(page, ctx)
                self._check()
                self.progress.emit(10)
                self._harvest_cover(page)
                self._check()
                self.progress.emit(20)
                if self.action == "reupload":
                    result = self._reupload_many(page)
                elif self.action == "delete":
                    result = self._delete(page)
                else:
                    raise RuntimeError(f"Неизвестное действие: {self.action}")
                self.progress.emit(100)
                self.succeeded.emit(result)
        except InterruptedError as exc:
            self.failed.emit(str(exc))
        except ProfileInUseError:
            self.failed.emit(get_profile_busy_user_message())
        except Exception as exc:
            self.failed.emit(str(exc))


class RulateChapterMaintenanceController(QObject):
    log = pyqtSignal(str)
    progress = pyqtSignal(int)
    busy = pyqtSignal(bool)
    finished = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, *, project_store: ProjectStore, parent=None):
        # Инициализирует controller одиночной delete и одиночной/массовой reupload операций.
        super().__init__(parent)
        self.project_store = project_store
        self._worker: RulateChapterMaintenanceWorker | None = None
        self._project_id = 0
        self._rulate_chapter_id = 0
        self._rulate_chapter_ids: list[int] = []
        self._action = ""

    def is_running(self) -> bool:
        return self._worker is not None and self._worker.isRunning()

    def start(self, *, project_id: int, account_id: int, rulate_chapter_id: int, action: str) -> None:
        # Сохраняет совместимый one-chapter API и делегирует общей batch-aware реализации.
        self._start(
            project_id=project_id,
            account_id=account_id,
            rulate_chapter_ids=[int(rulate_chapter_id or 0)],
            action=action,
        )

    def start_reupload_from_file(
        self, *, project_id: int, account_id: int, file_pairs: list[dict[str, Any]],
        delay_sec: float = 0.5,
        ads_free: bool = False,
        ads_paid: bool = False,
    ) -> None:
        # Файловые данные не записываются поверх локальных source/translated chapters.
        pairs = [dict(pair) for pair in file_pairs]
        if not pairs:
            raise ValueError("Не выбраны пары для перевыкладки из файла")
        ids = [int(pair.get("rulate_chapter_id") or 0) for pair in pairs]
        if any(rid <= 0 for rid in ids) or len(set(ids)) != len(ids):
            raise ValueError("В сопоставлении есть пустые либо повторные Rulate ID")
        self._start(
            project_id=project_id, account_id=account_id,
            rulate_chapter_ids=ids, action="reupload", file_pairs=pairs,
            delay_sec=delay_sec, ads_free=ads_free, ads_paid=ads_paid,
        )

    def start_reupload_many(self, *, project_id: int, account_id: int, rulate_chapter_ids: list[int]) -> None:
        # Запускает массовую перевыкладку выбранных Rulate-глав в одной browser-сессии.
        self._start(
            project_id=project_id,
            account_id=account_id,
            rulate_chapter_ids=rulate_chapter_ids,
            action="reupload",
        )

    def _start(self, *, project_id: int, account_id: int, rulate_chapter_ids: list[int],
               action: str, file_pairs: list[dict[str, Any]] | None = None,
               delay_sec: float = 0.0,
               ads_free: bool = False, ads_paid: bool = False) -> None:
        # Валидирует ownership и заранее собирает batch payloads одним bulk-read перед запуском worker.
        if self.is_running():
            raise RuntimeError("Операция с главой уже выполняется")
        pid = int(project_id or 0)
        aid = int(account_id or 0)
        ids = list(dict.fromkeys(int(value) for value in rulate_chapter_ids if int(value or 0) > 0))
        normalized = str(action or "").strip().lower()
        if normalized not in {"reupload", "delete"}:
            raise ValueError("Неизвестное действие с главой")
        if not ids:
            raise ValueError("Не выбраны Rulate-главы")
        if normalized == "delete" and len(ids) != 1:
            raise ValueError("Массовое удаление Rulate-глав запрещено")
        project = self.project_store.get_project(pid)
        account = self.project_store.get_account(aid)
        if not project or not account:
            raise ValueError("Проект или Rulate-аккаунт не найден")
        if int(project.get("account_id") or 0) != aid:
            raise ValueError("Проект принадлежит другому Rulate-аккаунту")
        payloads = self.project_store.get_rulate_chapter_maintenance_payloads(pid, ids)
        payload_by_id = {int(item.get("rulate_chapter_id") or 0): item for item in payloads}
        missing = [rid for rid in ids if rid not in payload_by_id]
        if missing:
            raise ValueError("Выбранные Rulate-главы отсутствуют в локальном TOC: " + ", ".join(str(rid) for rid in missing))
        ordered_payloads = [payload_by_id[rid] for rid in ids]
        if file_pairs is not None:
            from full_cycle_app.publishing.file_reupload import validate_file_reupload_targets
            if normalized != "reupload" or len(file_pairs) != len(ids):
                raise ValueError("Неверный набор файловых замен")
            validate_file_reupload_targets(ordered_payloads)
            for payload, pair in zip(ordered_payloads, file_pairs):
                if int(pair.get("rulate_chapter_id") or 0) != int(payload.get("rulate_chapter_id") or 0):
                    raise ValueError("Порядок файлового сопоставления не совпадает с Rulate ID")
                title = str(pair.get("new_title") or "").strip()
                html = str(pair.get("chapter_html") or "").strip()
                if not title or not html:
                    raise ValueError("Файловая глава без названия или текста")
                payload["file_reupload"] = {
                    "title": title, "html": html, "origin": str(pair.get("origin") or ""),
                }
        elif normalized == "reupload":
            unlinked = [rid for rid, payload in zip(ids, ordered_payloads) if not list(payload.get("translated_parts") or [])]
            if unlinked:
                raise ValueError("Нет связи с локальным переводом у Rulate ID: " + ", ".join(str(rid) for rid in unlinked))

        self._project_id = pid
        self._rulate_chapter_ids = ids
        self._rulate_chapter_id = ids[0] if len(ids) == 1 else 0
        self._action = normalized
        ad_pool = (
            self.project_store.list_ad_projects(exclude_project_id=pid)
            if file_pairs is not None and (ads_free or ads_paid) else []
        )
        worker = RulateChapterMaintenanceWorker(
            account=account, payloads=ordered_payloads, action=normalized,
            backup_dir=self.project_store.db_path.parent / "rulate_reupload_backups" if file_pairs is not None else None,
            project_id=pid, delay_sec=delay_sec, ad_pool=ad_pool,
            ads_free=bool(ads_free), ads_paid=bool(ads_paid), parent=self,
        )
        self._worker = worker
        worker.log.connect(self.log.emit)
        worker.progress.connect(self.progress.emit)
        worker.cover_found.connect(self._on_cover_found)
        worker.chapter_succeeded.connect(self._on_chapter_succeeded)
        worker.chapter_ad_saved.connect(self._on_chapter_ad_saved)
        worker.chapter_ad_failed.connect(self._on_chapter_ad_failed)
        worker.succeeded.connect(self._on_succeeded)
        worker.failed.connect(self._on_failed)
        worker.finished.connect(self._on_thread_finished)
        self.busy.emit(True)
        self.progress.emit(0)
        worker.start()

    def stop(self) -> None:
        if self._worker is not None:
            self._worker.stop()

    def shutdown(self) -> None:
        worker = self._worker
        if worker is not None:
            worker.stop()
            worker.wait(5000)

    def _on_cover_found(self, cover_url: str) -> None:
        if self.project_store.update_project_cover(self._project_id, str(cover_url or "")):
            self.log.emit("[RULATE-MAINT] Обложка проекта собрана попутно")

    def _on_chapter_succeeded(self, result: object) -> None:
        # Фиксирует каждый успешный remote reupload сразу, чтобы stop/ошибка не потеряли частичный прогресс batch.
        data = dict(result) if isinstance(result, dict) else {}
        rid = int(data.get("rulate_chapter_id") or 0)
        if rid > 0:
            self.project_store.mark_rulate_chapter_reuploaded(
                self._project_id,
                rid,
                chapter_title=str(data.get("chapter_title") or ""),
                chapter_html=str(data.get("chapter_html") or ""),
                mark_source_published=not bool(data.get("from_file")),
            )

    def _on_chapter_ad_saved(self, result: object) -> None:
        data = dict(result) if isinstance(result, dict) else {}
        rid = int(data.get("rulate_chapter_id") or 0)
        if rid <= 0:
            return
        try:
            self.project_store.upsert_chapter_ad(
                owner_project_id=self._project_id, rulate_chapter_id=rid,
                chapter_url=str(data.get("chapter_url") or ""),
                ad_html=str(data.get("ad_html") or ""),
                chosen_projects=list(data.get("chosen_projects") or []),
                needs_regen=False, last_action=str(data.get("action") or "create"),
            )
        except Exception as exc:
            self.log.emit(f"[REUPLOAD ADS WARN] Could not save ad mapping for {rid}: {exc}")

    def _on_chapter_ad_failed(self, result: object) -> None:
        data = dict(result) if isinstance(result, dict) else {}
        rid = int(data.get("rulate_chapter_id") or 0)
        if rid <= 0:
            return
        try:
            self.project_store.mark_chapter_ad_regen(
                owner_project_id=self._project_id, rulate_chapter_id=rid,
                chapter_url=str(data.get("chapter_url") or ""),
                error=str(data.get("error") or ""),
            )
        except Exception as exc:
            self.log.emit(f"[REUPLOAD ADS WARN] Could not mark ad for repair, chapter {rid}: {exc}")

    def _on_succeeded(self, result: object) -> None:
        # Завершает одиночную delete либо публикует итоговую статистику массовой перевыкладки.
        data = dict(result) if isinstance(result, dict) else {}
        action = str(data.get("action") or self._action)
        if action == "delete":
            db_result = self.project_store.mark_rulate_chapter_deleted(self._project_id, self._rulate_chapter_id)
            data.update(db_result)
            data["rulate_chapter_id"] = self._rulate_chapter_id
        else:
            succeeded_ids = [int(value) for value in (data.get("rulate_chapter_ids") or []) if int(value or 0) > 0]
            data["rulate_chapter_ids"] = succeeded_ids
            data["rulate_chapter_id"] = succeeded_ids[0] if len(succeeded_ids) == 1 else 0
        data["project_id"] = self._project_id
        self.finished.emit(data)

    def _on_failed(self, message: str) -> None:
        self.failed.emit(str(message or "Ошибка операции с Rulate-главой"))

    def _on_thread_finished(self) -> None:
        # Освобождает worker и batch identity после закрытия общей browser-сессии.
        self.busy.emit(False)
        self._worker = None
        self._rulate_chapter_ids = []
