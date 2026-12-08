from __future__ import annotations

from datetime import datetime, timedelta

from PyQt6.QtCore import QObject, pyqtSignal

from .browser import default_boosty_profile_dir
from .diagnostics import BoostyRunJournal
from .worker import BoostyFormTestWorker, BoostyLevelSyncWorker, BoostyProfileWorker, BoostyQueueWorker


class BoostyController(QObject):
    log = pyqtSignal(str)
    progress = pyqtSignal(int)
    busy = pyqtSignal(bool)
    auth_status_updated = pyqtSignal(object)
    levels_updated = pyqtSignal(object)
    post_updated = pyqtSignal(object)
    finished = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, *, project_store, parent=None):
        super().__init__(parent)
        self.store = project_store
        self._worker = None
        self._mode = ""
        self.journal_path = ""

    def is_running(self) -> bool:
        return bool(self._worker is not None and self._worker.isRunning())

    def ensure_account(self, creator_slug: str) -> dict:
        slug = str(creator_slug or "").strip().strip("/")
        if not slug:
            raise ValueError("Введите имя страницы Boosty")
        return self.store.ensure_boosty_account(
            creator_slug=slug,
            profile_dir=default_boosty_profile_dir(slug),
        )

    def _connect_auth_status(self, worker, account_id: int) -> None:
        signal = getattr(worker, "auth_status", None)
        if signal is not None:
            signal.connect(lambda status, aid=int(account_id): self._on_auth_status(aid, status))

    def open_profile(self, creator_slug: str) -> None:
        if self.is_running():
            raise RuntimeError("Boosty уже занят другой операцией")
        account = self.ensure_account(creator_slug)
        worker = BoostyProfileWorker(account=account, parent=self)
        self._worker = worker
        self._mode = "profile"
        worker.status.connect(self.log.emit)
        self._connect_auth_status(worker, int(account["id"]))
        worker.failed.connect(self._on_worker_failed)
        worker.finished.connect(self._on_thread_finished)
        self.busy.emit(True)
        self.progress.emit(0)
        worker.start()

    def sync_levels(self, creator_slug: str) -> None:
        if self.is_running():
            raise RuntimeError("Boosty уже занят другой операцией")
        account = self.ensure_account(creator_slug)
        worker = BoostyLevelSyncWorker(account=account, parent=self)
        self._worker = worker
        self._mode = "levels"
        worker.status.connect(self.log.emit)
        self._connect_auth_status(worker, int(account["id"]))
        worker.levels_ready.connect(lambda levels, aid=int(account["id"]): self._on_levels_ready(aid, levels))
        worker.failed.connect(self._on_worker_failed)
        worker.finished.connect(self._on_thread_finished)
        self.busy.emit(True)
        self.progress.emit(0)
        worker.start()

    def test_first_post(self, project_id: int, *, post_id: int | None = None,
                        account_id: int | None = None) -> None:
        if self.is_running():
            raise RuntimeError("Boosty уже занят другой операцией")
        settings = self.store.get_boosty_project_settings(int(project_id or 0))
        if not settings:
            raise ValueError("Сначала сформируйте очередь Boosty")
        target = int(account_id or settings.get("account_id") or 0)
        account = self.store.get_boosty_account(target)
        if not account:
            raise ValueError("Boosty-аккаунт не найден")
        self.store.require_boosty_book_account(int(project_id), int(account["id"]))
        posts = self.store.list_boosty_posts(project_id=int(project_id), statuses=("ready", "failed"))
        posts = [post for post in posts if int(post.get("account_id") or 0) == target]
        if post_id is not None:
            posts = [post for post in posts if int(post.get("id") or 0) == int(post_id)]
        if not posts:
            raise ValueError("Нет выбранной готовой части для теста формы")
        journal = BoostyRunJournal(self.store.db_path, mode="form_test", account_id=int(account["id"]),
                                  project_id=int(project_id))
        self.journal_path = str(journal.path)
        worker = BoostyFormTestWorker(account=account, post=posts[0], journal=journal, parent=self)
        self._worker = worker
        self._mode = "form_test"
        worker.status.connect(self.log.emit)
        self._connect_auth_status(worker, int(account["id"]))
        worker.completed.connect(
            lambda payload, aid=int(account["id"]): self._on_form_test_completed(aid, payload)
        )
        worker.failed.connect(self._on_worker_failed)
        worker.finished.connect(self._on_thread_finished)
        self.busy.emit(True)
        self.progress.emit(0)
        worker.start()

    def upload_project_queue(self, project_id: int, *, retry_failed: bool = False,
                             account_id: int | None = None, post_id: int | None = None) -> None:
        if self.is_running():
            raise RuntimeError("Boosty уже занят другой операцией")
        settings = self.store.get_boosty_project_settings(int(project_id or 0))
        if not settings:
            raise ValueError("Сначала сформируйте и сохраните очередь Boosty для проекта")
        target = int(account_id or settings.get("account_id") or 0)
        account = self.store.get_boosty_account(target)
        if not account:
            raise ValueError("Boosty-аккаунт не найден")
        statuses = ("ready", "failed") if retry_failed else ("ready",)
        posts = [post for post in self.store.list_boosty_posts(
            project_id=int(project_id), statuses=statuses
        ) if int(post["account_id"]) == target]
        if post_id is not None:
            posts = [post for post in posts if int(post.get("id") or 0) == int(post_id)]
        if not posts:
            raise ValueError("Нет готовых частей для выбранного Boosty-аккаунта")
        from .browser import parse_boosty_datetime
        now = datetime.now()
        for post in posts:
            scheduled = parse_boosty_datetime(post.get("scheduled_at"))
            current = datetime.now(scheduled.tzinfo) if scheduled.tzinfo else now
            if scheduled <= current + timedelta(minutes=1):
                raise ValueError(
                    f"У части {post.get('part_number')} устаревшее время отложенной публикации. "
                    "Установите новую дату до отправки: программа не будет публиковать пост немедленно."
                )
        journal = BoostyRunJournal(
            self.store.db_path, mode="single" if post_id is not None else "queue",
            account_id=target, project_id=int(project_id),
        )
        journal.record("queue_selected", post_count=len(posts), post_id=int(post_id or 0))
        self.journal_path = str(journal.path)
        worker = BoostyQueueWorker(account=account, posts=posts, store=self.store,
                                  journal=journal, parent=self)
        self._worker = worker
        self._mode = "queue"
        worker.status.connect(self.log.emit)
        self._connect_auth_status(worker, int(account["id"]))
        worker.progress.connect(self.progress.emit)
        worker.post_succeeded.connect(self.post_updated.emit)
        worker.post_failed.connect(self.post_updated.emit)
        worker.completed.connect(self._on_queue_completed)
        worker.failed.connect(self._on_worker_failed)
        worker.finished.connect(self._on_thread_finished)
        self.busy.emit(True)
        self.progress.emit(0)
        worker.start()

    def stop(self) -> None:
        worker = self._worker
        if worker is not None and worker.isRunning():
            worker.stop()

    def _on_auth_status(self, account_id: int, status: str) -> None:
        value = str(status or "").strip().lower()
        if value not in {"authorized", "auth_required", "new", "failed"}:
            return
        try:
            self.store.set_boosty_account_auth_status(account_id, value)
        except Exception as exc:
            self.log.emit(f"Не удалось сохранить статус входа Boosty: {exc}")
            return
        self.auth_status_updated.emit({"account_id": int(account_id), "status": value})

    def _on_levels_ready(self, account_id: int, levels: object) -> None:
        try:
            saved = self.store.replace_boosty_subscription_levels(account_id=account_id, levels=list(levels or []))
            self.store.set_boosty_account_auth_status(account_id, "authorized")
        except Exception as exc:
            self.failed.emit(str(exc))
            return
        self.auth_status_updated.emit({"account_id": int(account_id), "status": "authorized"})
        self.levels_updated.emit(saved)
        self.finished.emit({"mode": "levels", "account_id": account_id, "levels": saved})

    def _on_form_test_completed(self, account_id: int, payload: object) -> None:
        self._on_auth_status(account_id, "authorized")
        self.finished.emit({"mode": "form_test", **dict(payload or {})})

    def _on_queue_completed(self, payload: object) -> None:
        self.finished.emit({"mode": "queue", **(dict(payload) if isinstance(payload, dict) else {})})

    def _on_worker_failed(self, message: str) -> None:
        self.failed.emit(str(message or "Неизвестная ошибка Boosty"))

    def _on_thread_finished(self) -> None:
        worker = self._worker
        self._worker = None
        self._mode = ""
        self.busy.emit(False)
        if worker is not None:
            worker.deleteLater()

    def shutdown(self) -> None:
        self.stop()
        worker = self._worker
        if worker is not None and worker.isRunning():
            worker.wait(5000)


__all__ = ["BoostyController"]
