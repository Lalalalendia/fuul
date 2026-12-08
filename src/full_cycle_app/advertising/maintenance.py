from __future__ import annotations

from full_cycle_app.common.performance import profiled_page_goto

def _perf_goto(page, url, *args, **kwargs):
    return profiled_page_goto(page, url, *args, operation="publisher.ads", **kwargs)

import time
from typing import Any

from PyQt6.QtCore import QObject, QThread, pyqtSignal

from full_cycle_app.browser.profiles import ProfileInUseError, get_profile_busy_user_message, get_shared_profile_dir
from full_cycle_app.browser.runtime import managed_chrome_profile as managed_browser_profile
from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.advertising.block import build_ad_block
from full_cycle_app.advertising.bulk import prepare_bulk_chapter_ads
from full_cycle_app.advertising.fragment import upsert_ad_fragment

try:
    from playwright.sync_api import sync_playwright  # noqa: F401
except Exception:  # pragma: no cover
    sync_playwright = None


class ChapterAdMaintenanceWorker(QThread):
    """Browser-only worker for chapter advertising fragments.

    The expensive/decisional part is intentionally kept out of Chrome.  The
    controller prepares final ``ad_html`` and chosen project mappings first;
    once this worker starts it immediately opens the first chapter and performs
    only the proven old-program fragment add/replace flow.
    """

    log = pyqtSignal(str)
    progress = pyqtSignal(int)
    item_finished = pyqtSignal(object)
    item_failed = pyqtSignal(object)
    fatal = pyqtSignal(str)

    def __init__(
        self,
        *,
        account: dict[str, Any],
        tasks: list[dict[str, Any]],
        delay_sec: float = 0.5,
        parent=None,
    ):
        super().__init__(parent)
        self.account = dict(account or {})
        self.tasks = [dict(item) for item in tasks if isinstance(item, dict)]
        self.delay_sec = max(0.0, float(delay_sec or 0.0))
        self.is_running = True
        self.was_stopped = False
        account_id = int(self.account.get("id") or 0)
        login = str(self.account.get("login") or "")
        self.profile_path = get_shared_profile_dir(account_id, login=login)
        self.profile_path.mkdir(parents=True, exist_ok=True)

    def stop(self) -> None:
        self.was_stopped = True
        self.is_running = False

    def _ensure_running(self) -> None:
        if not self.is_running:
            raise RuntimeError("Обновление рекламы остановлено пользователем")

    def _emit_failed(self, task: dict[str, Any], error: str) -> None:
        result = dict(task)
        result["ok"] = False
        result["error"] = str(error or "Не удалось обновить рекламный fragment")
        self.item_failed.emit(result)

    def run(self) -> None:
        if sync_playwright is None:
            self.fatal.emit("Playwright не доступен")
            return

        account_id = int(self.account.get("id") or 0)
        try:
            with managed_browser_profile(self.profile_path, account_id, headless=False) as (_ctx, page):
                page.set_default_timeout(60000)
                total = len(self.tasks)
                if total <= 0:
                    self.progress.emit(100)
                    return

                # Old FragmentAddWorker behaviour: no home page, no login polling,
                # no cover refresh, no mapping generation inside the browser.
                # The very first navigation is the first chapter that needs work.
                self.log.emit(f"[ADS] Chrome готов; сразу открываю главы. Задач: {total}")

                done = 0
                for source_task in self.tasks:
                    if not self.is_running:
                        break

                    task = dict(source_task)
                    rid = int(task.get("rulate_chapter_id") or 0)
                    url = str(task.get("chapter_url") or "").strip()
                    title = str(task.get("chapter_title") or f"Глава {rid}")
                    if task.get("owner_project_title"):
                        title = f"{task['owner_project_title']} / {title}"
                    ad_html = str(task.get("ad_html") or "").strip()
                    chosen = list(task.get("chosen_projects") or [])

                    if rid <= 0 or not url:
                        error = "Некорректная Rulate-глава"
                        self._emit_failed(task, error)
                        self.log.emit(f"[ADS] ❌ {title}: {error}")
                        done += 1
                        self.progress.emit(int(done * 100 / max(1, total)))
                        continue
                    if not ad_html or not chosen:
                        error = "Рекламный HTML не был подготовлен до запуска Chrome"
                        self._emit_failed(task, error)
                        self.log.emit(f"[ADS] ❌ {title}: {error}")
                        done += 1
                        self.progress.emit(int(done * 100 / max(1, total)))
                        continue

                    last_error = ""
                    ok = False
                    for attempt in range(2):
                        if not self.is_running:
                            break
                        try:
                            suffix = "повтор" if attempt else "открываю главу"
                            self.log.emit(f"[ADS] {done + 1}/{total}: {title} | {suffix}")
                            response = _perf_goto(page, url, wait_until="domcontentloaded", timeout=30000)
                            if int(getattr(response, "status", 0) or 0) == 429:
                                error = "HTTP 429: Rulate ограничил частоту запросов; увеличьте паузу"
                                self._emit_failed(task, error)
                                self.log.emit(f"[ADS] {title}: {error}; пакет остановлен")
                                self.was_stopped = True
                                self.is_running = False
                                self.fatal.emit(error)
                                break
                            page.wait_for_timeout(350)
                            self._ensure_running()
                            action = upsert_ad_fragment(
                                page,
                                ad_html,
                                ensure_running=self._ensure_running,
                            )
                            result = dict(task)
                            result["action"] = action
                            result["ok"] = True
                            self.item_finished.emit(result)
                            self.log.emit(
                                f"[ADS] ✅ {title}: {'заменён' if action == 'replace' else 'создан'} рекламный fragment"
                            )
                            ok = True
                            break
                        except Exception as exc:
                            last_error = str(exc)
                            if attempt == 0 and self.is_running:
                                self.log.emit(f"[ADS] ⚠️ {title}: {last_error}; повторяю один раз")
                                page.wait_for_timeout(500)
                                continue

                    if not ok and self.is_running:
                        error = last_error or "Не удалось обновить рекламный fragment"
                        self._emit_failed(task, error)
                        self.log.emit(f"[ADS] ❌ {title}: {error}")

                    done += 1
                    self.progress.emit(int(done * 100 / max(1, total)))
                    if self.delay_sec > 0 and done < total and self.is_running:
                        deadline = time.time() + self.delay_sec
                        while self.is_running and time.time() < deadline:
                            self.msleep(100)

                if self.is_running:
                    self.progress.emit(100)
        except ProfileInUseError:
            self.fatal.emit(get_profile_busy_user_message())
        except Exception as exc:
            self.fatal.emit(str(exc))


class ChapterAdMaintenanceController(QObject):
    """Prepare advertising tasks first, then give Chrome only final fragment jobs."""

    log = pyqtSignal(str)
    progress = pyqtSignal(int)
    busy = pyqtSignal(bool)
    finished = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, *, project_store: ProjectStore, parent=None):
        super().__init__(parent)
        self.project_store = project_store
        self._worker: ChapterAdMaintenanceWorker | None = None
        self._project_id = 0
        self._requested = 0
        self._updated = 0
        self._failed_count = 0
        self._skipped_same = 0
        self._fatal = ""
        self._affected_project_ids: set[int] = set()
        self._skipped_unready = 0
        self._multi = False

    def is_running(self) -> bool:
        return self._worker is not None and self._worker.isRunning()

    def start(
        self,
        *,
        project_id: int,
        account_id: int,
        mode: str = "regen",
        rulate_chapter_ids: list[int] | tuple[int, ...] | None = None,
        delay_sec: float = 0.5,
    ) -> dict[str, int]:
        if self.is_running():
            raise RuntimeError("Обновление рекламы уже выполняется")

        project = self.project_store.get_project(project_id)
        account = self.project_store.get_account(account_id)
        if not project or not account:
            raise ValueError("Не найден проект или Rulate-аккаунт")
        if int(project.get("account_id") or 0) != int(account_id or 0):
            raise ValueError("Проект привязан к другому Rulate-аккаунту")

        normalized_mode = str(mode or "regen").strip().lower()
        # For the stale-only mode we can cheaply render/compare every saved
        # chapter locally.  This keeps cover HTML changes detectable without
        # opening any Rulate page just to decide whether work exists.
        query_mode = "all" if normalized_mode == "regen" else normalized_mode
        targets = self.project_store.list_project_ad_chapter_targets(
            project_id,
            mode=query_mode,
            rulate_chapter_ids=rulate_chapter_ids,
        )
        if not targets:
            raise ValueError("Нет глав для обновления рекламы в выбранном режиме")

        # Old-program orchestration: use the already collected project data and
        # prepare the final blocks BEFORE Chrome.  Cover collection/verification
        # is a separate concern and must never make the fragment worker sit on
        # the Rulate home page doing invisible work.
        pool = self.project_store.list_ad_projects(
            account_id=account_id,
            exclude_project_id=project_id,
        )
        if not pool:
            raise ValueError("В рекламном пуле нет других проектов с обложками")

        prepared_tasks: list[dict[str, Any]] = []
        skipped_same = 0
        prep_failed = 0

        self.log.emit(
            f"[ADS] Подготавливаю рекламу без Chrome: целей={len(targets)}, пул={len(pool)}"
        )
        for raw in targets:
            task = dict(raw)
            rid = int(task.get("rulate_chapter_id") or 0)
            url = str(task.get("chapter_url") or "").strip()
            title = str(task.get("chapter_title") or f"Глава {rid}")
            if rid <= 0 or not url:
                prep_failed += 1
                self.project_store.mark_chapter_ad_regen(
                    owner_project_id=project_id,
                    rulate_chapter_id=rid,
                    chapter_url=url,
                    error="Некорректная Rulate-глава при подготовке рекламы",
                )
                self.log.emit(f"[ADS] ❌ {title}: некорректный Rulate target")
                continue

            ad_html, chosen = build_ad_block(pool, seed_text=url, limit=4)
            if not ad_html or not chosen:
                prep_failed += 1
                self.project_store.mark_chapter_ad_regen(
                    owner_project_id=project_id,
                    rulate_chapter_id=rid,
                    chapter_url=url,
                    error="Не удалось собрать рекламный блок из локального пула",
                )
                self.log.emit(f"[ADS] ❌ {title}: не удалось собрать рекламный блок")
                continue

            task["ad_html"] = ad_html
            task["chosen_projects"] = [dict(row) for row in chosen]

            mapping_same = self.project_store.is_chapter_ad_mapping_same(
                project_id,
                rid,
                chosen,
                ad_html=ad_html,
            )
            if mapping_same and normalized_mode != "selected":
                skipped_same += 1
                if bool(int(task.get("needs_regen") or 0)):
                    self.project_store.clear_chapter_ad_regen_flag(project_id, rid)
                self.log.emit(f"[ADS] = {title}: mapping и HTML уже актуальны")
                continue

            prepared_tasks.append(task)

        if not prepared_tasks:
            if prep_failed:
                raise ValueError(
                    f"Нет готовых рекламных задач: ошибок подготовки={prep_failed}, актуально={skipped_same}"
                )
            raise ValueError(f"Все рекламные блоки уже актуальны: {skipped_same}")

        self._project_id = int(project_id or 0)
        self._affected_project_ids = {self._project_id}
        self._multi = False
        self._skipped_unready = 0
        self._requested = len(targets)
        self._updated = 0
        self._failed_count = prep_failed
        self._skipped_same = skipped_same
        self._fatal = ""

        worker = ChapterAdMaintenanceWorker(
            account=account,
            tasks=prepared_tasks,
            delay_sec=max(0.0, float(delay_sec or 0.0)),
            parent=self,
        )
        self._worker = worker
        worker.log.connect(self.log.emit)
        worker.progress.connect(self.progress.emit)
        worker.item_finished.connect(self._on_item_finished)
        worker.item_failed.connect(self._on_item_failed)
        worker.fatal.connect(self._on_fatal)
        worker.finished.connect(self._on_worker_finished)

        self.busy.emit(True)
        self.progress.emit(0)
        self.log.emit(
            f"[ADS] batch start | project={project_id} | mode={normalized_mode} | "
            f"targets={len(targets)} | browser_jobs={len(prepared_tasks)} | "
            f"same={skipped_same} | prep_failed={prep_failed}"
        )
        worker.start()
        return {
            "targets": len(targets),
            "changed": len(prepared_tasks),
            "skipped_same": skipped_same,
            "cleared_regen": skipped_same,
        }

    def start_bulk(
        self,
        *,
        account_id: int,
        owner_project_ids: list[int] | tuple[int, ...],
        advertised_project_ids: list[int] | tuple[int, ...],
        position: str,
        delay_sec: float = 3.0,
    ) -> dict[str, int]:
        """Manually place one ad fragment in first/last chapter of each owner book.

        This path deliberately ignores the *automatic* account pool mode: the
        user explicitly selected the advertised books. All ownership, covers,
        chapter IDs and self-advertising restrictions are revalidated here.
        """
        if self.is_running():
            raise RuntimeError("Обновление рекламы уже выполняется")
        plan = prepare_bulk_chapter_ads(
            self.project_store,
            account_id=account_id,
            owner_project_ids=owner_project_ids,
            advertised_project_ids=advertised_project_ids,
            position=position,
        )
        account = self.project_store.get_account(int(account_id))
        if not account:
            raise ValueError("Rulate-аккаунт не найден")
        tasks = plan["tasks"]
        skipped = plan["skipped"]
        self._project_id = 0
        self._affected_project_ids = {int(task["owner_project_id"]) for task in tasks}
        self._multi = True
        self._requested = len(owner_project_ids)
        self._updated = 0
        self._failed_count = 0
        self._skipped_same = 0
        self._skipped_unready = len(skipped)
        self._fatal = ""
        for row in skipped:
            self.log.emit(f"[ADS BULK] Пропуск {row['title']}: {row['reason']}")
        worker = ChapterAdMaintenanceWorker(
            account=account,
            tasks=tasks,
            delay_sec=max(0.0, float(delay_sec)),
            parent=self,
        )
        self._worker = worker
        worker.log.connect(self.log.emit)
        worker.progress.connect(self.progress.emit)
        worker.item_finished.connect(self._on_item_finished)
        worker.item_failed.connect(self._on_item_failed)
        worker.fatal.connect(self._on_fatal)
        worker.finished.connect(self._on_worker_finished)
        self.busy.emit(True)
        self.progress.emit(0)
        self.log.emit(
            f"[ADS BULK] start | account={account_id} | position={position} | "
            f"books={len(owner_project_ids)} | chapters={len(tasks)} | "
            f"skipped={len(skipped)} | delay={delay_sec:.1f}s"
        )
        worker.start()
        return {"targets": len(owner_project_ids), "changed": len(tasks),
                "skipped": len(skipped)}

    def stop(self) -> None:
        if self._worker is not None:
            self.log.emit("[ADS] stop requested")
            self._worker.stop()

    def shutdown(self) -> None:
        worker = self._worker
        if worker is not None:
            worker.stop()
            worker.wait(5000)

    def _on_item_finished(self, payload: object) -> None:
        if not isinstance(payload, dict):
            return
        data = dict(payload)
        rid = int(data.get("rulate_chapter_id") or 0)
        owner_project_id = int(data.get("owner_project_id") or self._project_id or 0)
        try:
            self.project_store.upsert_chapter_ad(
                owner_project_id=owner_project_id,
                rulate_chapter_id=rid,
                chapter_url=str(data.get("chapter_url") or ""),
                ad_html=str(data.get("ad_html") or ""),
                chosen_projects=list(data.get("chosen_projects") or []),
                needs_regen=False,
                last_action=str(data.get("action") or "replace"),
            )
            self._updated += 1
        except Exception as exc:
            self._failed_count += 1
            self.project_store.mark_chapter_ad_regen(
                owner_project_id=owner_project_id,
                rulate_chapter_id=rid,
                chapter_url=str(data.get("chapter_url") or ""),
                error=f"DB mapping save failed: {exc}",
            )
            self.log.emit(f"[ADS WARN] fragment сохранён, но mapping не записан: {exc}")

    def _on_item_failed(self, payload: object) -> None:
        if not isinstance(payload, dict):
            return
        data = dict(payload)
        self._failed_count += 1
        self.project_store.mark_chapter_ad_regen(
            owner_project_id=int(data.get("owner_project_id") or self._project_id or 0),
            rulate_chapter_id=int(data.get("rulate_chapter_id") or 0),
            chapter_url=str(data.get("chapter_url") or ""),
            error=str(data.get("error") or ""),
        )

    def _on_fatal(self, message: str) -> None:
        self._fatal = str(message or "Ошибка обновления рекламы")

    def _on_worker_finished(self) -> None:
        worker = self._worker
        stopped = bool(worker.was_stopped) if worker is not None else False
        summary = {
            "project_id": self._project_id,
            "requested": self._requested,
            "updated": self._updated,
            "failed": self._failed_count,
            "skipped_same": self._skipped_same,
            "skipped": self._skipped_unready,
            "project_ids": sorted(self._affected_project_ids) if self._multi else [],
            "stopped": stopped,
        }
        self.busy.emit(False)
        self._worker = None
        if self._fatal:
            message = self._fatal
            self._fatal = ""
            self.failed.emit(message)
            return
        self.log.emit(
            f"[ADS] batch finished | updated={self._updated} | failed={self._failed_count} | same={self._skipped_same}"
        )
        self.finished.emit(summary)
