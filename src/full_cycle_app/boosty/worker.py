from __future__ import annotations

from pathlib import Path
from threading import Event

from PyQt6.QtCore import QThread, pyqtSignal

from full_cycle_app.browser.runtime import managed_chrome_profile
from full_cycle_app.browser.sessions import ManualChromeSessionBusyError, ManualChromeSessionRegistry
from full_cycle_app.browser.profiles import ProfileInUseError, get_profile_busy_user_message

from .browser import (
    BOOSTY_BASE_URL,
    BoostyAuthRequiredError,
    BoostyPublishUncertainError,
    BoostyCancelledBeforePublish,
    BoostyWebClient,
    boosty_browser_owner_id,
    boosty_tag_from_post_title,
    parse_boosty_datetime,
)


class BoostyProfileWorker(QThread):
    """Open the dedicated Boosty Chrome profile for completely manual login/use."""

    status = pyqtSignal(str)
    auth_status = pyqtSignal(str)
    failed = pyqtSignal(str)

    def __init__(self, *, account: dict, parent=None):
        super().__init__(parent)
        self.account = dict(account or {})
        self._stop_event = Event()
        self._closed_event = Event()

    def stop(self) -> None:
        self._stop_event.set()

    def _close_for_automation(self, _reason: str = "automation") -> bool:
        self._stop_event.set()
        return True

    def run(self) -> None:
        account_id = int(self.account.get("id") or 0)
        slug = str(self.account.get("creator_slug") or "").strip().strip("/")
        profile = Path(str(self.account.get("profile_dir") or ""))
        if account_id <= 0 or not slug or not str(profile):
            self.failed.emit("Некорректные настройки Boosty-аккаунта")
            return

        owner_id = boosty_browser_owner_id(account_id)
        token = None
        try:
            token = ManualChromeSessionRegistry.register(
                owner_id,
                "ручной вход Boosty",
                self._close_for_automation,
                self._closed_event,
            )
            with managed_chrome_profile(
                profile,
                owner_id,
                headless=False,
                preempt_manual=False,
            ) as (ctx, page):
                page.set_default_timeout(30_000)
                self.status.emit("Открываю отдельный профиль Chrome для Boosty…")
                self.status.emit(
                    "Ручной режим: программа НЕ будет перенаправлять вкладку. "
                    "Войдите в Boosty обычным способом. После входа закройте Chrome "
                    "и нажмите 'Обновить уровни'."
                )
                try:
                    page.goto(BOOSTY_BASE_URL + "/", wait_until="domcontentloaded", timeout=60_000)
                    page.bring_to_front()
                except Exception as exc:
                    self.status.emit(f"Boosty открыт, но стартовая страница не загрузилась полностью: {exc}")

                while not self._stop_event.wait(0.4):
                    try:
                        if not ctx.pages:
                            break
                    except Exception:
                        break
                self.status.emit(
                    "Профиль Boosty закрыт. Если вход выполнен, нажмите 'Обновить уровни'."
                )
        except ManualChromeSessionBusyError as exc:
            self.failed.emit(str(exc))
        except ProfileInUseError:
            self.failed.emit(get_profile_busy_user_message())
        except Exception as exc:
            self.failed.emit(f"Не удалось открыть ручной профиль Boosty: {exc}")
        finally:
            self._closed_event.set()
            if token is not None:
                ManualChromeSessionRegistry.unregister(owner_id, token)


class BoostyLevelSyncWorker(QThread):
    status = pyqtSignal(str)
    auth_status = pyqtSignal(str)
    levels_ready = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, *, account: dict, parent=None):
        super().__init__(parent)
        self.account = dict(account or {})
        self._stop_requested = False

    def stop(self) -> None:
        self._stop_requested = True

    def run(self) -> None:
        account_id = int(self.account.get("id") or 0)
        slug = str(self.account.get("creator_slug") or "").strip()
        profile = Path(str(self.account.get("profile_dir") or ""))
        if account_id <= 0 or not slug or not str(profile):
            self.failed.emit("Некорректные настройки Boosty-аккаунта")
            return
        try:
            with managed_chrome_profile(profile, boosty_browser_owner_id(account_id), headless=False) as (_ctx, page):
                if self._stop_requested:
                    return
                page.set_default_timeout(30_000)
                client = BoostyWebClient(
                    page,
                    creator_slug=slug,
                    status=self.status.emit,
                    auth_status=self.auth_status.emit,
                )
                client.open_new_post(wait_for_login=False, login_timeout_ms=12_000)
                if self._stop_requested:
                    return
                levels = client.discover_subscription_levels()
                self.levels_ready.emit(levels)
        except BoostyAuthRequiredError as exc:
            self.auth_status.emit("auth_required")
            self.failed.emit(str(exc))
        except Exception as exc:
            self.failed.emit(str(exc))


class BoostyFormTestWorker(QThread):
    status = pyqtSignal(str)
    auth_status = pyqtSignal(str)
    completed = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, *, account: dict, post: dict, journal=None, parent=None):
        super().__init__(parent)
        self.account = dict(account or {})
        self.post = dict(post or {})
        self.journal = journal
        self._stop_requested = False

    def stop(self) -> None:
        self._stop_requested = True

    def run(self) -> None:
        account_id = int(self.account.get("id") or 0)
        slug = str(self.account.get("creator_slug") or "").strip()
        profile = Path(str(self.account.get("profile_dir") or ""))
        try:
            with managed_chrome_profile(profile, boosty_browser_owner_id(account_id), headless=False) as (_ctx, page):
                page.set_default_timeout(30_000)
                client = BoostyWebClient(
                    page,
                    creator_slug=slug,
                    status=self.status.emit,
                    auth_status=self.auth_status.emit,
                    should_stop=lambda: self._stop_requested,
                    trace=lambda event, details: self.journal.record(
                        "form_" + event, post_id=int(self.post.get("id") or 0), **details
                    ) if self.journal else None,
                )
                # Use the exact same eight-step form preparation as real publishing.
                # This method stops after validation and never clicks Publish.
                title = str(self.post.get("title") or "")
                body = str(self.post.get("body_text") or "")
                access_mode = str(self.post.get("access_mode") or "subscribers")
                level_name = str(self.post.get("subscription_level_name") or "").strip() or None
                scheduled_at = parse_boosty_datetime(self.post.get("scheduled_at"))
                client.prepare_post(
                    title=title,
                    body=body,
                    tag_name=boosty_tag_from_post_title(title),
                    access_mode=access_mode,
                    level_name=level_name,
                    scheduled_at=scheduled_at,
                )
                self.status.emit(
                    "Тестовая форма заполнена. Кнопка 'Опубликовать пост' НЕ нажата. "
                    "Проверьте Boosty глазами и закройте окно Chrome."
                )
                while not self._stop_requested:
                    try:
                        if page.is_closed():
                            break
                    except Exception:
                        break
                    self.msleep(500)
                if self.journal:
                    self.journal.record("form_test_done", post_id=int(self.post.get("id") or 0), status="ok")
                self.completed.emit({"post_id": int(self.post.get("id") or 0), "ok": True})
        except BoostyAuthRequiredError as exc:
            if self.journal:
                self.journal.record("form_test_error", error_type=type(exc).__name__, error_message=str(exc))
            self.auth_status.emit("auth_required")
            self.failed.emit(str(exc))
        except Exception as exc:
            if self.journal:
                self.journal.record("form_test_error", error_type=type(exc).__name__, error_message=str(exc))
            self.failed.emit(str(exc))


class BoostyQueueWorker(QThread):
    status = pyqtSignal(str)
    auth_status = pyqtSignal(str)
    progress = pyqtSignal(int)
    post_succeeded = pyqtSignal(object)
    post_failed = pyqtSignal(object)
    completed = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, *, account: dict, posts: list[dict], store, journal=None, parent=None):
        super().__init__(parent)
        self.account = dict(account or {})
        self.posts = [dict(post) for post in (posts or [])]
        self.store = store
        self.journal = journal
        self._stop_requested = False

    def stop(self) -> None:
        self._stop_requested = True

    def run(self) -> None:
        account_id = int(self.account.get("id") or 0)
        slug = str(self.account.get("creator_slug") or "").strip()
        profile = Path(str(self.account.get("profile_dir") or ""))
        if account_id <= 0 or not slug or not self.posts:
            self.failed.emit("Очередь Boosty не подготовлена")
            return

        uploaded = 0
        failed = 0
        current_post_id = 0

        def trace(event: str, details: dict) -> None:
            if self.journal:
                self.journal.record("form_" + event, post_id=current_post_id, **details)

        if self.journal:
            self.status.emit("Журнал Boosty: " + str(self.journal.path))
        try:
            with managed_chrome_profile(profile, boosty_browser_owner_id(account_id), headless=False) as (_ctx, page):
                page.set_default_timeout(30_000)
                client = BoostyWebClient(
                    page,
                    creator_slug=slug,
                    status=self.status.emit,
                    auth_status=self.auth_status.emit,
                    trace=trace,
                    should_stop=lambda: self._stop_requested,
                )
                total = len(self.posts)
                for position, post in enumerate(self.posts, start=1):
                    if self._stop_requested:
                        self.status.emit("Загрузка Boosty остановлена пользователем")
                        break
                    post_id = int(post.get("id") or 0)
                    current_post_id = post_id
                    if self.journal:
                        self.journal.record(
                            "post_started", post_id=post_id,
                            position=position, total=total,
                            part_number=int(post.get("part_number") or 0),
                            body_chars=len(str(post.get("body_text") or "")),
                        )
                    title = str(post.get("title") or "")
                    body = str(post.get("body_text") or "")
                    level_name = str(post.get("subscription_level_name") or "").strip() or None
                    scheduled_at = parse_boosty_datetime(post.get("scheduled_at"))
                    access_mode = str(post.get("access_mode") or "subscribers")
                    self.status.emit(
                        f"Boosty {position}/{total}: {title} — главы {int(post.get('first_chapter_index') or 0)}–{int(post.get('last_chapter_index') or 0)}"
                    )
                    self.store.set_boosty_post_status(post_id, status="uploading", last_error="")
                    result = None
                    try:
                        result = client.publish_post(
                            title=title,
                            body=body,
                            tag_name=boosty_tag_from_post_title(title),
                            access_mode=access_mode,
                            level_name=level_name,
                            scheduled_at=scheduled_at,
                        )
                        final_status = "scheduled" if result.scheduled else "published"
                        self.store.set_boosty_post_status(
                            post_id,
                            status=final_status,
                            remote_url=result.remote_url,
                            last_error="",
                            confirmation_method="browser",
                        )
                        self.store.set_boosty_account_auth_status(account_id, "authorized")
                        uploaded += 1
                        if self.journal:
                            self.journal.record("post_confirmed", post_id=post_id, status=final_status,
                                                url=result.remote_url)
                        payload = {
                            "post_id": post_id,
                            "title": title,
                            "status": final_status,
                            "remote_url": result.remote_url,
                            "scheduled_at": scheduled_at.isoformat(timespec="minutes"),
                        }
                        self.post_succeeded.emit(payload)
                        self.progress.emit(int(position * 100 / total))
                    except BoostyCancelledBeforePublish as exc:
                        # No remote publish click occurred: return to a retryable ready state.
                        self.store.set_boosty_post_status(post_id, status="ready", last_error="")
                        if self.journal:
                            self.journal.record("post_stopped_before_click", post_id=post_id,
                                                stage=client.last_stage, status="ready")
                        self.status.emit(str(exc))
                        break
                    except BoostyAuthRequiredError as exc:
                        failed += 1
                        error = str(exc)
                        if self.journal:
                            self.journal.record("post_error", post_id=post_id, stage=client.last_stage,
                                                error_type=type(exc).__name__, error_message=error,
                                                status="failed")
                        self.store.set_boosty_account_auth_status(account_id, "auth_required")
                        self.auth_status.emit("auth_required")
                        self.store.set_boosty_post_status(
                            post_id,
                            status="failed",
                            last_error=error,
                            increment_retry=True,
                        )
                        self.post_failed.emit({"post_id": post_id, "title": title, "error": error, "status": "failed"})
                        self.status.emit(f"Boosty требует повторный вход: {error}")
                        break
                    except BoostyPublishUncertainError as exc:
                        failed += 1
                        error = str(exc)
                        if self.journal:
                            self.journal.record("post_error", post_id=post_id, stage=client.last_stage,
                                                error_type=type(exc).__name__, error_message=error,
                                                status="uncertain")
                        self.store.set_boosty_post_status(
                            post_id,
                            status="uncertain",
                            last_error=error,
                            increment_retry=False,
                        )
                        self.post_failed.emit({"post_id": post_id, "title": title, "error": error, "status": "uncertain"})
                        self.status.emit(f"Требуется ручная проверка {title}: {error}")
                        break
                    except Exception as exc:
                        failed += 1
                        error = str(exc)
                        # If a valid post URL was already returned but a subsequent
                        # local commit failed, never mark the attempt retryable.
                        ambiguous = result is not None
                        target_status = "uncertain" if ambiguous or client.last_stage in {"publish_click", "publish_confirmed"} else "failed"
                        if self.journal:
                            self.journal.record("post_error", post_id=post_id, stage=client.last_stage,
                                                error_type=type(exc).__name__, error_message=error,
                                                status=target_status)
                        self.store.set_boosty_post_status(
                            post_id,
                            status=target_status,
                            last_error=error,
                            increment_retry=(target_status == "failed"),
                        )
                        self.post_failed.emit({"post_id": post_id, "title": title, "error": error, "status": target_status})
                        self.status.emit(f"Ошибка Boosty на {title}: {error}")
                        # Preserve chronological order: later posts remain ready.
                        break
        except Exception as exc:
            if self.journal:
                self.journal.record("run_error", error_type=type(exc).__name__, error_message=str(exc))
            self.failed.emit(str(exc))
            return

        if self.journal:
            self.journal.record("run_completed", uploaded=uploaded, failed=failed,
                                remaining=max(0, len(self.posts) - uploaded - failed),
                                stop_requested=bool(self._stop_requested))
        self.completed.emit({
            "uploaded": uploaded,
            "failed": failed,
            "stopped": bool(self._stop_requested),
            "remaining": max(0, len(self.posts) - uploaded - failed),
        })


__all__ = [
    "BoostyProfileWorker",
    "BoostyLevelSyncWorker",
    "BoostyFormTestWorker",
    "BoostyQueueWorker",
]
