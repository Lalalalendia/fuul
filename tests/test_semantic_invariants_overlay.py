"""High-value behavioral tests for the full-cycle workflow.

These tests intentionally exercise durable state transitions and failure
boundaries.  They are kept in one overlay file so the archive can be applied
to the original project without touching production code.
"""

from __future__ import annotations

import contextlib
import hashlib
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from full_cycle_app.common.pipeline import PipelineContext
from full_cycle_app.publishing.content import prepare_chapter_for_publish
from full_cycle_app.publishing.controller import PublishRequest, PublisherController
from full_cycle_app.rulate.chapter_sync import RulateChapterSyncWorker
from full_cycle_app.storage.backup import DatabaseBackupManager
from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.translation.gemini.core.queue.debt import DebtOperations
from full_cycle_app.translation.gemini.core.queue.snapshots import SnapshotsOperations
from full_cycle_app.translation.gemini.core.queue.tasks import TasksOperations
from full_cycle_app.translation.gemini.core.queue.helpers import _decode_payload


def _make_store(tmp_path: Path, chapter_count: int = 1) -> tuple[ProjectStore, int, int, int]:
    """Create one account/project/source with deterministic source chapters."""
    store = ProjectStore(tmp_path / "projects.sqlite3")
    account_id = store.add_account(
        login="semantic-tests",
        site_user_id=10101,
        account_url="https://tl.rulate.ru/users/10101",
    )
    project_id = store.add_project(
        rulate_book_id=9090,
        rulate_url="https://tl.rulate.ru/book/9090",
        title_ru="Semantic test book",
        account_id=account_id,
    )
    source_id = store.add_or_update_source(
        project_id=project_id,
        source_book_id=8080,
        source_url="https://example.test/book/8080",
        domain="example.test",
        external_book_id="8080",
        toc_count=chapter_count,
    )
    store.save_source_chapters(
        project_source_id=source_id,
        chapters=[
            {
                "chapter_index": index,
                "chapter_title": f"Chapter {index}",
                "chapter_url": f"https://example.test/book/8080/{index}",
                "source_text": f"Source text {index}",
                "parse_status": "saved",
            }
            for index in range(1, chapter_count + 1)
        ],
    )
    return store, account_id, project_id, source_id


def _save_translation(store: ProjectStore, source_id: int, chapter_index: int, text: str) -> None:
    store.save_chapter_translations(
        project_source_id=source_id,
        translations=[
            {
                "chapter_index": chapter_index,
                "translated_html": f"<h1>Chapter {chapter_index}</h1><p>{text}</p>",
                "translated_text": text,
                "translation_status": "translated",
            }
        ],
    )


class _Signal:
    def __init__(self) -> None:
        self.callbacks: list = []

    def connect(self, callback) -> None:
        self.callbacks.append(callback)

    def emit(self, *args) -> None:
        for callback in tuple(self.callbacks):
            callback(*args)


class _FakeUploadWorker:
    """Only the controller boundary is needed; no browser is opened."""

    last: "_FakeUploadWorker | None" = None

    def __init__(self, **kwargs) -> None:
        self.kwargs = kwargs
        self.status_signal = _Signal()
        self.progress_signal = _Signal()
        self.chapter_created = _Signal()
        self.chapter_published = _Signal()
        self.chapter_failed = _Signal()
        self.chapter_ad_saved = _Signal()
        self.chapter_ad_failed = _Signal()
        self.ad_pool_covers_refreshed = _Signal()
        self.cover_found = _Signal()
        self.finished = _Signal()
        self.started = False
        _FakeUploadWorker.last = self

    def isRunning(self) -> bool:
        return False

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        return None

    def wait(self, _timeout: int) -> bool:
        return True

    def deleteLater(self) -> None:
        return None


def test_publisher_selects_only_ready_unpublished_chapters(tmp_path: Path, monkeypatch) -> None:
    """Controller selection must not enqueue untranslated or terminal rows."""
    store, account_id, project_id, source_id = _make_store(tmp_path, chapter_count=3)
    diagnostics = None
    try:
        _save_translation(store, source_id, 1, "ready chapter")
        _save_translation(store, source_id, 3, "already published")
        store.mark_chapter_published(
            project_source_id=source_id,
            chapter_index=3,
            rulate_chapter_id=3003,
        )

        monkeypatch.setattr(
            "full_cycle_app.publishing.controller.VisualChapterUploadWorker",
            _FakeUploadWorker,
        )
        from full_cycle_app.common.diagnostics import DiagnosticsStore

        diagnostics = DiagnosticsStore(tmp_path / "diagnostics.sqlite3")
        controller = PublisherController(project_store=store, diagnostics=diagnostics)
        controller.start(
            PublishRequest(
                project_id=project_id,
                project_source_id=source_id,
                account_id=account_id,
                chapter_indexes=(1, 2, 3),
                ads_free=False,
                ads_paid=False,
            )
        )

        worker = _FakeUploadWorker.last
        assert worker is not None and worker.started
        assert [item["num"] for item in worker.kwargs["chapters"]] == [1]
        rows = {row["chapter_index"]: row for row in store.list_source_chapters(source_id)}
        assert rows[1]["publish_status"] == "publishing"
        assert rows[2]["publish_status"] == ""
        assert rows[3]["publish_status"] == "published"
    finally:
        if diagnostics is not None:
            diagnostics.close()
        store.close()


def test_publish_retry_reuses_remote_id_after_save_failure(tmp_path: Path) -> None:
    """A failed edit/save keeps the remote identity in the next prepared payload."""
    store, _account_id, _project_id, source_id = _make_store(tmp_path)
    try:
        _save_translation(store, source_id, 1, "retryable chapter")
        assert store.mark_publish_pending(project_source_id=source_id, chapter_indexes=[1]) == 1
        store.mark_chapter_remote_created(
            project_source_id=source_id,
            chapter_index=1,
            rulate_chapter_id=7070,
        )
        store.mark_chapter_publish_failed(
            project_source_id=source_id,
            chapter_index=1,
            error="CKEditor save verification failed",
        )

        row = store.list_source_chapters(source_id)[0]
        prepared = prepare_chapter_for_publish(row)
        assert row["publish_status"] == "failed"
        assert row["rulate_chapter_id"] == 7070
        assert prepared["rulate_chapter_id"] == 7070
    finally:
        store.close()


def test_publish_snapshot_failure_does_not_rollback_successful_chapters(tmp_path: Path, monkeypatch) -> None:
    """A post-publish TOC failure cannot turn a durable chapter success into a failure."""

    class _Diagnostics:
        def record(self, *args, **kwargs) -> int:
            return 1

    store, account_id, project_id, source_id = _make_store(tmp_path, chapter_count=2)
    try:
        _save_translation(store, source_id, 1, "published body")
        _save_translation(store, source_id, 2, "second body")
        assert store.mark_publish_pending(project_source_id=source_id, chapter_indexes=[1]) == 1
        store.record_published_rulate_chapter(
            project_id=project_id,
            project_source_id=source_id,
            chapter_index=1,
            rulate_chapter_id=1001,
            chapter_number=1,
            chapter_title="Chapter 1",
            chapter_html="<p>published body</p>",
            is_paid=False,
            is_delayed=False,
        )
        controller = PublisherController(project_store=store, diagnostics=_Diagnostics())
        controller._request = PublishRequest(
            project_id=project_id,
            project_source_id=source_id,
            account_id=account_id,
            chapter_indexes=(1,),
        )
        controller._context = PipelineContext.create(str(project_id))
        controller._published = {1}

        class _FinishedWorker:
            final_book_snapshot = {"bookDetected": True}
            final_stats_snapshot = None
            final_stats_error = ""

            @staticmethod
            def is_running() -> bool:
                return True

            @staticmethod
            def deleteLater() -> None:
                return None

        controller._worker = _FinishedWorker()
        monkeypatch.setattr(
            "full_cycle_app.publishing.controller.normalize_rulate_book_snapshot",
            lambda _snapshot: (_ for _ in ()).throw(RuntimeError("TOC unavailable")),
        )
        summaries: list[dict] = []
        logs: list[str] = []
        controller.finished.connect(summaries.append)
        controller.log.connect(logs.append)

        controller._on_finished()

        assert summaries and summaries[0]["published"] == 1
        assert summaries[0]["failed"] == 0
        assert store.list_source_chapters(source_id)[0]["publish_status"] == "published"
        assert store.get_project(project_id)["status"] == "publish_ready"
        assert any("TOC unavailable" in message for message in logs)
    finally:
        store.close()


class _QueueHarness(TasksOperations, DebtOperations, SnapshotsOperations):
    """Small file-backed runtime harness for queue mixins without a QApplication."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self._gate = threading.RLock()
        self._chancellor_lock = threading.RLock()
        self._materialized_bytes_cache: dict[str, str] = {}
        self._messages: list[str] = []
        self._debt_cache_lock = threading.Lock()
        self._debt_state_revision = 0
        self._pending_debt_cache_revision = -1
        self._pending_debt_cache = False
        self._debt_summary_cache_revision = -1
        self._debt_summary_cache = None
        self._recovery_snapshot_path = None
        self._recovery_epub_path = None
        self._checkpoint_state_lock = threading.Lock()
        self._checkpoint_write_lock = threading.Lock()
        self._checkpoint_timer = None
        self._checkpoint_dirty = False
        self._get_or_create_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 15000")
        return conn

    def _get_conn(self) -> sqlite3.Connection:
        return self._connect()

    @contextlib.contextmanager
    def _get_write_conn(self, *, debt_changed: bool = False):
        with self._gate:
            conn = self._connect()
            try:
                conn.execute("BEGIN IMMEDIATE")
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
        if debt_changed:
            self._invalidate_translation_debt_cache()

    @contextlib.contextmanager
    def _get_read_only_conn(self):
        with self._gate:
            conn = self._connect()
            try:
                conn.execute("PRAGMA query_only = 1")
                yield conn
            finally:
                conn.close()

    def _get_or_create_schema(self) -> None:
        conn = self._connect()
        try:
            self._create_schema(conn)
        finally:
            conn.close()

    def _create_schema(self, conn: sqlite3.Connection) -> None:
        with conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS tasks (
                    task_id TEXT PRIMARY KEY,
                    payload TEXT NOT NULL,
                    status TEXT NOT NULL,
                    worker_id TEXT,
                    sequence INTEGER,
                    priority INTEGER DEFAULT 0 NOT NULL,
                    estimated_request_cost INTEGER NOT NULL DEFAULT 1,
                    task_type TEXT NOT NULL DEFAULT ''
                );
                CREATE TABLE IF NOT EXISTS task_errors (
                    error_id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL,
                    error_type TEXT NOT NULL,
                    timestamp REAL NOT NULL,
                    FOREIGN KEY (task_id) REFERENCES tasks(task_id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS chunk_results (
                    task_id TEXT PRIMARY KEY,
                    translated_content TEXT NOT NULL,
                    provider_id TEXT NOT NULL,
                    FOREIGN KEY (task_id) REFERENCES tasks(task_id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS translation_debts (
                    debt_id TEXT PRIMARY KEY,
                    parent_task_id TEXT NOT NULL,
                    debt_kind TEXT NOT NULL,
                    job_id TEXT NOT NULL,
                    chapter_path TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    source_chars INTEGER NOT NULL DEFAULT 0,
                    result_json TEXT,
                    status TEXT NOT NULL,
                    worker_id TEXT,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    error TEXT,
                    FOREIGN KEY (parent_task_id) REFERENCES tasks(task_id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS glossary_results (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL,
                    timestamp REAL NOT NULL,
                    chapters_json TEXT,
                    original TEXT NOT NULL,
                    rus TEXT,
                    note TEXT
                );
                CREATE TABLE IF NOT EXISTS meta_info (
                    key TEXT PRIMARY KEY,
                    value TEXT
                );
                """
            )

    def _invalidate_translation_debt_cache(self) -> None:
        with self._debt_cache_lock:
            self._debt_state_revision += 1
            self._pending_debt_cache_revision = -1
            self._debt_summary_cache_revision = -1
            self._debt_summary_cache = None

    def _safe_request_ui_update(self) -> None:
        return None

    def _notify_work_change(self) -> None:
        return None

    def _schedule_recovery_checkpoint(self) -> None:
        return None

    def _log(self, message: str) -> None:
        self._messages.append(str(message))

    def _get_task_display_name(self, payload) -> str:
        return str(payload[2] if len(payload) > 2 else payload[0])

    def note_primary_translation_progress(self, *args, **kwargs) -> None:
        return None

    def _get_epub_signature(self, epub_path: str) -> str:
        digest = hashlib.sha256()
        with open(epub_path, "rb") as handle:
            for block in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(block)
        return digest.hexdigest()


def _queue_payload() -> tuple[str, str, str]:
    return ("epub", "/tmp/book.epub", "chapter.xhtml")


def test_queue_claim_has_one_owner_under_concurrency(tmp_path: Path) -> None:
    """One durable pending row may be claimed by exactly one worker."""
    queue = _QueueHarness(tmp_path / "queue.sqlite3")
    queue.add_pending_tasks([_queue_payload()])
    try:
        with ThreadPoolExecutor(max_workers=12) as pool:
            claims = list(pool.map(lambda index: queue.get_next_task(f"worker-{index}"), range(12)))
        owned = [(index, claim) for index, claim in enumerate(claims) if claim is not None]
        assert len(owned) == 1
        with queue._get_read_only_conn() as conn:
            row = conn.execute("SELECT status, worker_id FROM tasks").fetchone()
        assert row["status"] == "in_progress"
        assert row["worker_id"] == f"worker-{owned[0][0]}"
    finally:
        queue._messages.clear()


def test_stale_worker_cannot_commit_after_rescue(tmp_path: Path) -> None:
    """A rescued worker's late result must not overwrite the new owner's result."""
    queue = _QueueHarness(tmp_path / "queue.sqlite3")
    queue.add_pending_tasks([_queue_payload()])
    try:
        first = queue.get_next_task("worker-old")
        assert first is not None
        assert queue.rescue_task_by_worker_id("worker-old")
        second = queue.get_next_task("worker-new")
        assert second is not None and second[0] == first[0]

        assert not queue.task_done_with_content("worker-old", first, "stale", "old-provider")
        assert queue.task_done_with_content("worker-new", second, "fresh", "new-provider")
        with queue._get_read_only_conn() as conn:
            task = conn.execute("SELECT status, worker_id FROM tasks").fetchone()
            result = conn.execute("SELECT translated_content, provider_id FROM chunk_results").fetchone()
        assert task["status"] == "completed"
        assert task["worker_id"] == "worker-new"
        assert dict(result) == {"translated_content": "fresh", "provider_id": "new-provider"}
    finally:
        queue._messages.clear()


def test_recovery_debt_finishes_parent_without_second_provider_translation(tmp_path: Path) -> None:
    """Closing targeted debt requeues a finalize-only parent with its durable result."""
    queue = _QueueHarness(tmp_path / "queue.sqlite3")
    queue.add_pending_tasks([_queue_payload()])
    try:
        parent = queue.get_next_task("primary")
        assert parent is not None
        debt_ids = queue.defer_task_for_translation_debt(
            "primary",
            parent,
            checkpoint={"cursor": 4},
            debts=[
                {
                    "debt_kind": "alignment",
                    "job_id": "job-1",
                    "chapter_path": "chapter.xhtml",
                    "payload": {"source_texts": ["one source sentence"]},
                }
            ],
        )
        assert len(debt_ids) == 1
        claimed = queue.claim_translation_debt_pack("recovery", max_jobs=1)
        assert len(claimed) == 1
        debt = claimed[0]
        outcome = queue.complete_translation_debt_pack(
            "recovery",
            {
                debt["debt_id"]: {
                    "scope_hash": debt["payload"]["scope_hash"],
                    "translated_text": "repaired alignment",
                }
            },
            {},
        )
        assert outcome["parents_local_finalize"] == 1
        with queue._get_read_only_conn() as conn:
            task = conn.execute("SELECT status, payload FROM tasks").fetchone()
            debt_row = conn.execute("SELECT status, result_json FROM translation_debts").fetchone()
        payload = _decode_payload(task["payload"])
        assert task["status"] == "pending"
        assert payload[3]["recovery_checkpoint"]["finalize_only"] is True
        assert debt_row["status"] == "completed"
        assert "repaired alignment" in debt_row["result_json"]
    finally:
        queue._messages.clear()


def test_queue_snapshot_for_other_epub_is_rejected_without_mutation(tmp_path: Path) -> None:
    """A recovery snapshot for another book is rejected before live state changes."""
    queue = _QueueHarness(tmp_path / "queue.sqlite3")
    queue.add_pending_tasks([_queue_payload()])
    epub_a = tmp_path / "book-a.epub"
    epub_b = tmp_path / "book-b.epub"
    epub_a.write_bytes(b"PK\x03\x04book-a")
    epub_b.write_bytes(b"PK\x03\x04book-b")
    snapshot = tmp_path / "queue_snapshot.db"
    try:
        assert queue.save_queue_snapshot(str(snapshot), str(epub_a))
        with pytest.raises(ValueError, match="хеш не совпал"):
            queue.inspect_queue_snapshot(str(snapshot), str(epub_b))
        with queue._get_read_only_conn() as conn:
            status = conn.execute("SELECT status FROM tasks").fetchone()[0]
        assert status == "pending"
    finally:
        queue._messages.clear()


def test_source_fetch_failure_keeps_last_good_chapter(tmp_path: Path) -> None:
    """A monitor failure updates error metadata, not the last good chapter cache."""
    store, _account_id, _project_id, source_id = _make_store(tmp_path)
    try:
        before = store.list_source_chapters(source_id)[0]
        store.mark_source_check_failure(
            project_source_id=source_id,
            error="network timeout",
            checked_at="2026-08-23T10:00:00Z",
            next_check_at="2026-08-23T10:15:00Z",
            consecutive_errors=2,
        )
        after = store.list_source_chapters(source_id)[0]
        source = store.get_project_source(source_id)
        assert after["source_text"] == before["source_text"]
        assert after["parse_status"] == before["parse_status"]
        assert source["last_check_error"] == "network timeout"
        assert source["consecutive_errors"] == 2
    finally:
        store.close()


def test_rulate_text_sync_flushes_partial_results_on_stop(tmp_path: Path, monkeypatch) -> None:
    """Cooperative stop still commits the browser results collected before it."""
    import full_cycle_app.rulate.chapter_sync as chapter_sync_module

    class _Store:
        def __init__(self) -> None:
            self.batches: list[dict] = []

        def get_project(self, _project_id: int) -> dict:
            return {"account_id": 1, "rulate_book_id": 9090}

        def get_account(self, _account_id: int) -> dict:
            return {"id": 1, "login": "semantic-tests"}

        def rulate_sync_counts(self, _project_id: int) -> dict:
            return {"total": 2}

        def list_rulate_chapters_pending_text(self, _project_id: int) -> list[dict]:
            return [
                {"rulate_chapter_id": 11, "chapter_url": "https://rulate.test/11", "chapter_title": "one"},
                {"rulate_chapter_id": 12, "chapter_url": "https://rulate.test/12", "chapter_title": "two"},
            ]

        def apply_rulate_text_sync_batch(self, project_id: int, *, successes, failures) -> None:
            self.batches.append({"project_id": project_id, "successes": successes, "failures": failures})

    class _Page:
        def set_default_timeout(self, _timeout: int) -> None:
            return None

        def wait_for_timeout(self, _timeout: int) -> None:
            return None

    class _Flow:
        def __init__(self, worker: RulateChapterSyncWorker) -> None:
            self.worker = worker

        def check_auth_on_page(self, _page) -> None:
            return None

        def collect_current_chapter(self, _page) -> str:
            return "first chapter html"

    @contextlib.contextmanager
    def _browser_profile(*_args, **_kwargs):
        yield object(), _Page()

    store = _Store()
    worker = RulateChapterSyncWorker(project_store=store, project_id=7, mode="text")
    monkeypatch.setattr(chapter_sync_module, "get_shared_profile_dir", lambda *_args, **_kwargs: tmp_path)
    monkeypatch.setattr(chapter_sync_module, "managed_browser_profile", _browser_profile)
    monkeypatch.setattr(chapter_sync_module, "_perf_goto", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(chapter_sync_module, "ReimportChapterFetchFlow", lambda **_kwargs: _Flow(worker))

    checks = 0

    def _check_running_for_test() -> None:
        nonlocal checks
        checks += 1
        if checks >= 5:
            raise InterruptedError("Rulate sync остановлен пользователем")

    monkeypatch.setattr(worker, "_check_running", _check_running_for_test)

    with pytest.raises(InterruptedError):
        worker._collect_texts()
    assert store.batches == [
        {"project_id": 7, "successes": [(11, "first chapter html")], "failures": []}
    ]


def test_remote_rulate_deletion_releases_local_published_state(tmp_path: Path) -> None:
    """A fresh remote TOC removes local publish markers and stale links."""
    store, _account_id, project_id, source_id = _make_store(tmp_path)
    try:
        store.replace_rulate_chapter_snapshot(
            project_id,
            [
                {"rulate_chapter_id": 501, "chapter_url": "https://rulate.test/501", "chapter_title": "old"},
                {"rulate_chapter_id": 502, "chapter_url": "https://rulate.test/502", "chapter_title": "keep"},
            ],
        )
        store.add_source_rulate_links(project_id, source_id, [1], [501])
        store.mark_chapter_published(
            project_source_id=source_id,
            chapter_index=1,
            rulate_chapter_id=501,
        )

        store.replace_rulate_chapter_snapshot(
            project_id,
            [{"rulate_chapter_id": 502, "chapter_url": "https://rulate.test/502", "chapter_title": "keep"}],
        )

        row = store.list_source_chapters(source_id)[0]
        assert row["publish_status"] == ""
        assert row["rulate_chapter_id"] == 0
        assert store.list_source_rulate_links(project_id, source_id) == []
        assert [row["rulate_chapter_id"] for row in store.list_rulate_chapters(project_id)] == [502]
    finally:
        store.close()


def test_backup_restore_roundtrip_preserves_latest_wal_data(tmp_path: Path) -> None:
    """Restore uses a consistent SQLite snapshot and removes stale sidecar state."""
    db_path = tmp_path / "projects.sqlite3"
    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE state (id INTEGER PRIMARY KEY, value TEXT NOT NULL)")
        conn.execute("INSERT INTO state VALUES (1, 'before backup')")
        conn.commit()

    manager = DatabaseBackupManager(tmp_path)
    backup = manager.create_backup(reason="manual")
    assert backup is not None

    with sqlite3.connect(db_path) as conn:
        conn.execute("UPDATE state SET value = 'after backup' WHERE id = 1")
        conn.commit()

    manager.schedule_restore(backup.path)
    result = manager.apply_pending_restore()
    assert result is not None
    assert result["restored"] == ["projects.sqlite3"]
    assert not Path(str(db_path) + "-wal").exists()
    with sqlite3.connect(db_path) as conn:
        assert conn.execute("SELECT value FROM state WHERE id = 1").fetchone()[0] == "before backup"
    assert not manager.pending_restore_path.exists()


def test_translation_manual_edit_survives_source_refresh_and_retry(tmp_path: Path) -> None:
    """Manual translation is protected from both source refresh and AI retry."""
    store, _account_id, _project_id, source_id = _make_store(tmp_path)
    try:
        _save_translation(store, source_id, 1, "AI v1")
        store.save_chapter_translation_edit(
            project_source_id=source_id,
            chapter_index=1,
            translated_html="<h1>Chapter 1</h1><p>Manual v1</p>",
            translated_text="Manual v1",
        )
        store.save_source_chapters(
            project_source_id=source_id,
            chapters=[
                {
                    "chapter_index": 1,
                    "chapter_title": "Chapter 1",
                    "chapter_url": "https://example.test/book/8080/1",
                    "source_text": "Refreshed source text",
                    "parse_status": "saved",
                }
            ],
        )
        assert store.save_chapter_translations(
            project_source_id=source_id,
            translations=[
                {
                    "chapter_index": 1,
                    "translated_html": "<p>AI v2</p>",
                    "translated_text": "AI v2",
                    "translation_status": "translated",
                }
            ],
        ) == 0
        row = store.list_source_chapters(source_id)[0]
        assert row["source_text"] == "Refreshed source text"
        assert row["translated_text"] == "Manual v1"
        assert row["translation_status"] == "stale"
        assert row["translation_edited_at"]
    finally:
        store.close()
