from __future__ import annotations

from dataclasses import dataclass
import re
from PyQt6.QtCore import QObject, pyqtSignal

from full_cycle_app.common.diagnostics import DiagnosticsStore
from full_cycle_app.common.pipeline import PipelineContext, PipelineStage
from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.publishing.content import prepare_chapter_for_publish
from full_cycle_app.publishing.worker import VisualChapterUploadWorker
from full_cycle_app.rulate.book_snapshot import normalize_rulate_book_snapshot
from full_cycle_app.rulate.statistics import persist_rulate_stats_snapshot


@dataclass(frozen=True, slots=True)
class PublishRequest:
    project_id: int
    project_source_id: int
    account_id: int
    chapter_indexes: tuple[int, ...]
    chapter_options: tuple[tuple[int, bool, bool], ...] = ()
    delayed: bool = True
    subscription: bool = True
    delay_sec: float = 0.5
    schedule_mode: str = "fixed"
    spread_duration_sec: float = 0.0
    ads_free: bool = True
    ads_paid: bool = False


class PublisherController(QObject):
    log = pyqtSignal(str)
    progress = pyqtSignal(int)
    busy = pyqtSignal(bool)
    finished = pyqtSignal(object)
    chapter_published = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, *, project_store: ProjectStore, diagnostics: DiagnosticsStore, parent=None):
        # Инициализирует publisher boundary поверх existing VisualChapterUploadWorker.
        super().__init__(parent)
        self.project_store = project_store
        self.diagnostics = diagnostics
        self._worker: VisualChapterUploadWorker | None = None
        self._context: PipelineContext | None = None
        self._request: PublishRequest | None = None
        self._published: set[int] = set()
        self._failed: set[int] = set()
        self._stop_requested = False
        self._prepared_by_index: dict[int, dict] = {}

    def is_running(self) -> bool:
        # Сообщает, занят ли existing uploader активной публикацией.
        return self._worker is not None and self._worker.isRunning()

    def start(self, request: PublishRequest) -> None:
        # Валидирует project/account/chapters и запускает existing uploader ровно с prepared in-memory chapters.
        if self.is_running():
            raise RuntimeError("Выкладка уже выполняется")
        project = self.project_store.get_project(request.project_id)
        account = self.project_store.get_account(request.account_id)
        source = self.project_store.get_project_source(request.project_source_id)
        if not project:
            raise ValueError("Проект не найден")
        if not account:
            raise ValueError("Rulate-аккаунт не найден")
        if int(project.get("account_id") or 0) != int(request.account_id or 0):
            raise ValueError("Проект привязан к другому Rulate-аккаунту")
        if not source or int(source.get("project_id") or 0) != int(request.project_id or 0):
            raise ValueError("Источник не принадлежит проекту")
        indexes = tuple(sorted({int(value) for value in request.chapter_indexes if int(value or 0) > 0}))
        if not indexes:
            raise ValueError("Не выбраны главы для выкладки")
        schedule_mode = str(request.schedule_mode or "fixed")
        if schedule_mode not in {"fixed", "spread"}:
            raise ValueError("Неизвестный режим выкладки")
        if schedule_mode == "spread" and not 0.0 < float(request.spread_duration_sec) <= 31_536_000.0:
            raise ValueError("Период выкладки должен быть больше нуля и не длиннее года")
        rows = self.project_store.list_source_chapters_by_indexes(request.project_source_id, list(indexes))
        option_by_index = {
            int(chapter_index): (bool(subscription), bool(delayed))
            for chapter_index, subscription, delayed in request.chapter_options
            if int(chapter_index or 0) > 0
        }
        prepared = []
        skipped_unready = []
        skipped_published = []
        for row in rows:
            index = int(row.get("chapter_index") or 0)
            if str(row.get("publish_status") or "") == "published":
                skipped_published.append(index)
                continue
            if str(row.get("translation_status") or "") not in {"translated", "edited"} or not str(row.get("translated_text") or "").strip():
                skipped_unready.append(index)
                continue
            item = prepare_chapter_for_publish(row)
            subscription, delayed = option_by_index.get(
                index,
                (bool(request.subscription), bool(request.delayed)),
            )
            item["is_paid"] = bool(subscription)
            item["is_delayed"] = bool(delayed)
            prepared.append(item)
        if not prepared:
            if skipped_published and not skipped_unready:
                raise ValueError("Все выбранные главы уже выложены")
            raise ValueError("Среди выбранных глав нет готовых переводов для выкладки")
        prepared_indexes = tuple(int(item["num"]) for item in prepared)
        self._prepared_by_index = {int(item["num"]): dict(item) for item in prepared}
        pending = self.project_store.mark_publish_pending(
            project_source_id=request.project_source_id,
            chapter_indexes=list(prepared_indexes),
        )
        if pending != len(prepared_indexes):
            raise RuntimeError("Не удалось атомарно подготовить все главы к выкладке")
        self._context = PipelineContext.create(str(request.project_id))
        self._request = PublishRequest(
            project_id=request.project_id,
            project_source_id=request.project_source_id,
            account_id=request.account_id,
            chapter_indexes=prepared_indexes,
            chapter_options=tuple(
                (
                    int(item["num"]),
                    bool(item.get("is_paid", request.subscription)),
                    bool(item.get("is_delayed", request.delayed)),
                )
                for item in prepared
            ),
            delayed=bool(request.delayed),
            subscription=bool(request.subscription),
            delay_sec=max(0.0, float(request.delay_sec)),
            schedule_mode=schedule_mode,
            spread_duration_sec=float(request.spread_duration_sec) if schedule_mode == "spread" else 0.0,
            ads_free=bool(request.ads_free),
            ads_paid=bool(request.ads_paid),
        )
        self._published = set()
        self._failed = set()
        self._stop_requested = False
        self.project_store.set_state(request.project_id, stage="publisher", status="publish_running")
        self.diagnostics.record(
            self._context,
            PipelineStage.PUBLISHER,
            "publish_started",
            "Rulate visual upload started",
            details={
                "account_id": request.account_id,
                "rulate_book_id": int(project.get("rulate_book_id") or 0),
                "project_source_id": request.project_source_id,
                "chapter_indexes": list(prepared_indexes),
                "skipped_unready": skipped_unready,
                "skipped_published": skipped_published,
                "delayed": bool(request.delayed),
                "subscription": bool(request.subscription),
                "chapter_options": [
                    {
                        "chapter_index": int(item["num"]),
                        "subscription": bool(item.get("is_paid", request.subscription)),
                        "delayed": bool(item.get("is_delayed", request.delayed)),
                    }
                    for item in prepared
                ],
                "delay_sec": max(0.0, float(request.delay_sec)),
                "schedule_mode": schedule_mode,
                "spread_duration_sec": float(request.spread_duration_sec) if schedule_mode == "spread" else 0.0,
                "ads_free": bool(request.ads_free),
                "ads_paid": bool(request.ads_paid),
            },
        )
        ads_requested = any(
            bool(request.ads_paid) if bool(item.get("is_paid", request.subscription)) else bool(request.ads_free)
            for item in prepared
        )
        ad_pool = (
            self.project_store.list_ad_projects(exclude_project_id=request.project_id)
            if ads_requested
            else []
        )
        if ads_requested:
            self.log.emit(
                f"[PUBLISH] Рекламный пул из локальной БД: {len(ad_pool)} проектов; "
                "синхронная перепроверка обложек перед выкладкой отключена"
            )
        self._worker = VisualChapterUploadWorker(
            account=account,
            book_db_id=request.project_id,
            book_id_site=int(project.get("rulate_book_id") or 0),
            filepath="",
            publish=True,
            visible=True,
            post_open=bool(request.delayed),
            subscription=bool(request.subscription),
            db=None,
            delay_sec=max(0.0, float(request.delay_sec)),
            spread_duration_sec=float(request.spread_duration_sec) if schedule_mode == "spread" else 0.0,
            chapters=prepared,
            ad_pool=ad_pool,
            ads_free=bool(request.ads_free),
            ads_paid=bool(request.ads_paid),
            stats_needs_full_history=self.project_store.rulate_stats_needs_full_history(request.project_id),
        )
        self._worker.status_signal.connect(self._on_status)
        self._worker.progress_signal.connect(self.progress.emit)
        self._worker.chapter_created.connect(self._on_chapter_created)
        self._worker.chapter_published.connect(self._on_chapter_published)
        self._worker.chapter_failed.connect(self._on_chapter_failed)
        self._worker.chapter_ad_saved.connect(self._on_chapter_ad_saved)
        self._worker.chapter_ad_failed.connect(self._on_chapter_ad_failed)
        self._worker.ad_pool_covers_refreshed.connect(self._on_ad_pool_covers_refreshed)
        self._worker.cover_found.connect(self._on_cover_found)
        self._worker.finished.connect(self._on_finished)
        self.busy.emit(True)
        self.progress.emit(0)
        self.log.emit(
            f"[PUBLISH] start | account={account.get('login')} | book={project.get('rulate_book_id')} | chapters={len(prepared)}"
        )
        self._worker.start()

    def _on_ad_pool_covers_refreshed(self, payload: object) -> None:
        updates = list(payload) if isinstance(payload, (list, tuple)) else []
        changed = 0
        for raw in updates:
            if not isinstance(raw, dict):
                continue
            if self.project_store.update_project_cover_verified(
                int(raw.get("project_id") or 0),
                str(raw.get("cover_url") or ""),
            ):
                changed += 1
        if changed:
            self.log.emit(f"[PUBLISH] Исправлены обложки рекламного пула: {changed}")

    def _on_cover_found(self, cover_url: str) -> None:
        request = self._request
        if request is None:
            return
        if self.project_store.update_project_cover(request.project_id, str(cover_url or "")):
            self.log.emit("[PUBLISH] Обложка проекта собрана попутно")

    def stop(self) -> None:
        # Передаёт stop в existing worker, не завершая QThread принудительно.
        worker = self._worker
        if worker is None:
            return
        self._stop_requested = True
        self.log.emit("[PUBLISH] stop requested")
        worker.stop()

    def shutdown(self) -> None:
        # Просит активный uploader завершиться и ограниченно ждёт thread teardown при закрытии приложения.
        worker = self._worker
        if worker is None:
            return
        worker.stop()
        worker.wait(5000)

    def _on_status(self, message: str, success: bool) -> None:
        # Проксирует existing uploader status в общий проектный лог без интерпретации browser flow.
        prefix = "OK" if success else "..."
        self.log.emit(f"[UPLOAD {prefix}] {message}")

    def _on_chapter_created(self, chapter_index: int, rulate_chapter_id: int) -> None:
        # Фиксирует remote identity сразу после create, ещё до CKEditor/save.
        # Это делает retry/resume идемпотентным: при ошибке сохраняется тот же ID.
        request = self._request
        context = self._context
        if request is None:
            return
        index = int(chapter_index or 0)
        rid = int(rulate_chapter_id or 0)
        self.project_store.mark_chapter_remote_created(
            project_source_id=request.project_source_id,
            chapter_index=index,
            rulate_chapter_id=rid,
        )
        prepared = self._prepared_by_index.get(index)
        if isinstance(prepared, dict):
            prepared["rulate_chapter_id"] = rid
        if context is not None:
            self.diagnostics.record(
                context.for_chapter(str(index)),
                PipelineStage.PUBLISHER,
                "chapter_remote_created",
                "Rulate chapter created; edit/save pending",
                details={"rulate_chapter_id": rid, "account_id": request.account_id},
            )

    def _on_chapter_published(self, chapter_index: int, rulate_chapter_id: int) -> None:
        # Фиксирует успешную главу в project DB и structured diagnostics.
        request = self._request
        context = self._context
        if request is None or context is None:
            return
        index = int(chapter_index or 0)
        prepared = dict(self._prepared_by_index.get(index) or {})
        title = str(prepared.get("title") or f"Глава {index}")
        match = re.search(r"(?:глава|chapter)\s*№?\s*(\d+)", title, flags=re.IGNORECASE)
        chapter_number = int(match.group(1)) if match else None
        self.project_store.record_published_rulate_chapter(
            project_id=request.project_id,
            project_source_id=request.project_source_id,
            chapter_index=index,
            rulate_chapter_id=int(rulate_chapter_id or 0),
            chapter_number=chapter_number,
            chapter_title=title,
            chapter_html=str(prepared.get("html") or ""),
            is_paid=bool(prepared.get("is_paid", request.subscription)),
            is_delayed=bool(prepared.get("is_delayed", request.delayed)),
        )
        self._published.add(index)
        self.chapter_published.emit({
            "project_id": request.project_id,
            "project_source_id": request.project_source_id,
            "chapter_index": index,
            "rulate_chapter_id": int(rulate_chapter_id or 0),
        })
        self.diagnostics.record(
            context.for_chapter(str(index)),
            PipelineStage.PUBLISHER,
            "chapter_published",
            "Rulate chapter created and translation verified",
            details={"rulate_chapter_id": int(rulate_chapter_id or 0), "account_id": request.account_id},
        )

    def _on_chapter_ad_saved(self, payload: object) -> None:
        # Mapping рекламы пишется только после подтверждённого сохранения fragment-а на Rulate.
        request = self._request
        if request is None or not isinstance(payload, dict):
            return
        data = dict(payload)
        chapter_id = int(data.get("rulate_chapter_id") or 0)
        if chapter_id <= 0:
            return
        try:
            self.project_store.upsert_chapter_ad(
                owner_project_id=request.project_id,
                rulate_chapter_id=chapter_id,
                chapter_url=str(data.get("chapter_url") or ""),
                ad_html=str(data.get("ad_html") or ""),
                chosen_projects=list(data.get("chosen_projects") or []),
                needs_regen=False,
                last_action=str(data.get("action") or "create"),
            )
            self.log.emit(
                f"[ADS] mapping saved | chapter={chapter_id} | projects={len(data.get('chosen_projects') or [])}"
            )
        except Exception as exc:
            self.log.emit(f"[ADS WARN] Не удалось сохранить mapping рекламы для главы {chapter_id}: {exc}")

    def _on_chapter_ad_failed(self, payload: object) -> None:
        # Сбой post-publish рекламы превращается в durable needs_regen, не в повтор публикации главы.
        request = self._request
        if request is None or not isinstance(payload, dict):
            return
        data = dict(payload)
        chapter_id = int(data.get("rulate_chapter_id") or 0)
        if chapter_id <= 0:
            return
        try:
            self.project_store.mark_chapter_ad_regen(
                owner_project_id=request.project_id,
                rulate_chapter_id=chapter_id,
                chapter_url=str(data.get("chapter_url") or ""),
                error=str(data.get("error") or ""),
            )
        except Exception as exc:
            self.log.emit(f"[ADS WARN] Не удалось поставить needs_regen для главы {chapter_id}: {exc}")

    def _on_chapter_failed(self, chapter_index: int, error: str) -> None:
        # Фиксирует terminal existing error одной главы без потери остальных задач очереди.
        request = self._request
        context = self._context
        if request is None or context is None:
            return
        index = int(chapter_index or 0)
        self.project_store.mark_chapter_publish_failed(
            project_source_id=request.project_source_id,
            chapter_index=index,
            error=str(error or ""),
        )
        self._failed.add(index)
        self.diagnostics.record(
            context.for_chapter(str(index)),
            PipelineStage.PUBLISHER,
            "chapter_failed",
            str(error or "Rulate publish failed"),
            details={"account_id": request.account_id},
        )

    def _on_finished(self) -> None:
        # Закрывает DB-state оставшихся глав и публикует один terminal summary всего upload run.
        worker = self._worker
        request = self._request
        context = self._context
        if worker is None or request is None or context is None:
            self._cleanup()
            return
        stopped = bool(self._stop_requested or not worker.is_running)

        # The uploader deliberately returns to /book/<id> after the final
        # successful chapter and captures the live TOC.  Persist that snapshot
        # before emitting the terminal result so delayed chapter dates/buffer
        # metadata are already current when the project card refreshes.
        toc_synced = False
        toc_count = 0
        raw_snapshot = getattr(worker, "final_book_snapshot", None)
        if isinstance(raw_snapshot, dict) and bool(raw_snapshot.get("bookDetected")):
            try:
                chapters, cover_url, site_status, lifecycle_status = normalize_rulate_book_snapshot(raw_snapshot)
                toc_count = self.project_store.replace_rulate_chapter_snapshot(
                    request.project_id,
                    chapters,
                    cover_url=cover_url,
                    site_status=site_status,
                    lifecycle_status=lifecycle_status,
                )
                toc_synced = True
                delayed_count = sum(1 for item in chapters if bool(item.get("is_delayed")))
                self.log.emit(
                    f"[PUBLISH] post-publish TOC snapshot saved | chapters={toc_count} | delayed={delayed_count}"
                )
            except Exception as exc:
                # Publication itself already succeeded; a TOC refresh failure
                # is logged but must not turn published chapters into failures.
                self.log.emit(f"[PUBLISH WARN] post-publish TOC snapshot save failed: {exc}")

        stats_synced = False
        stats_rows = 0
        stats_error = str(getattr(worker, "final_stats_error", "") or "").strip()
        raw_stats = getattr(worker, "final_stats_snapshot", None)
        if isinstance(raw_stats, dict):
            try:
                persisted_stats = persist_rulate_stats_snapshot(
                    self.project_store,
                    request.project_id,
                    raw_stats,
                )
                stats_rows = int(persisted_stats.get("saved") or 0)
                stats_synced = True
                period = str(persisted_stats.get("period_label") or "")
                self.log.emit(
                    f"[PUBLISH] post-publish statistics saved | rows={stats_rows} | period={period or '—'}"
                )
            except Exception as exc:
                stats_error = str(exc).strip() or exc.__class__.__name__
                try:
                    self.project_store.mark_rulate_stats_sync(request.project_id, error=stats_error)
                except Exception:
                    pass
                self.log.emit(f"[PUBLISH WARN] post-publish statistics save failed: {stats_error}")
        elif stats_error:
            try:
                self.project_store.mark_rulate_stats_sync(request.project_id, error=stats_error)
            except Exception:
                pass
            self.log.emit(f"[PUBLISH WARN] post-publish statistics collect failed: {stats_error}")

        remaining = self.project_store.finish_publish_pending(
            project_source_id=request.project_source_id,
            chapter_indexes=list(request.chapter_indexes),
            stopped=stopped,
        )
        if stopped:
            status = "publish_stopped"
        elif self._failed or remaining:
            status = "publish_partial"
        else:
            status = "publish_ready"
        self.project_store.set_state(request.project_id, stage="publisher", status=status)
        summary = {
            "project_id": request.project_id,
            "project_source_id": request.project_source_id,
            "account_id": request.account_id,
            "requested": len(request.chapter_indexes),
            "published": len(self._published),
            "failed": len(self._failed) + int(remaining or 0),
            "stopped": stopped,
            "toc_synced": toc_synced,
            "rulate_chapters": toc_count,
            "stats_synced": stats_synced,
            "stats_rows": stats_rows,
            "stats_error": stats_error,
        }
        self.diagnostics.record(
            context,
            PipelineStage.PUBLISHER,
            status,
            "Rulate visual upload finished",
            details=summary,
        )
        self.busy.emit(False)
        if stopped:
            self.log.emit(
                f"[PUBLISH] stopped | published={summary['published']} | failed={summary['failed']} | requested={summary['requested']}"
            )
        else:
            self.log.emit(
                f"[PUBLISH] finished | published={summary['published']} | failed={summary['failed']} | requested={summary['requested']}"
            )
        self.finished.emit(summary)
        self._cleanup()

    def _cleanup(self) -> None:
        # Отвязывает завершённый existing QThread и очищает run-scoped state controller-а.
        worker = self._worker
        if worker is not None:
            worker.deleteLater()
        self._worker = None
        self._context = None
        self._request = None
        self._published = set()
        self._failed = set()
        self._stop_requested = False
        self._prepared_by_index = {}
