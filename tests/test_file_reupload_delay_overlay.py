"""Offline regression tests for the file-reupload inter-chapter delay overlay.

The real Qt/Playwright browser is not needed to exercise worker pacing logic.
"""
from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest


ROOT = Path(__file__).resolve().parents[1] / "src" / "full_cycle_app"


def _worker_methods() -> tuple[object, object]:
    source = (ROOT / "publishing" / "chapter_maintenance.py").read_text(encoding="utf8")
    tree = ast.parse(source)
    worker = next(node for node in tree.body
                  if isinstance(node, ast.ClassDef) and node.name == "RulateChapterMaintenanceWorker")
    methods = [node for node in worker.body if isinstance(node, ast.FunctionDef)
               and node.name in {"_wait_between_chapters", "_reupload_many"}]
    namespace: dict[str, object] = {"Any": Any}
    exec(compile(ast.Module(body=methods, type_ignores=[]), "chapter_maintenance.py", "exec"), namespace)
    return namespace["_wait_between_chapters"], namespace["_reupload_many"]


class _Signal:
    def __init__(self, events: list[tuple]):
        self.events = events

    def emit(self, value):
        self.events.append(("emit", value))


class _FakeWorker:
    _wait_between_chapters, _reupload_many = _worker_methods()

    def __init__(self, ids: list[int], *, delay_sec: float, fail_ids=(), stop_during_wait=False):
        self.payloads = [{"rulate_chapter_id": rid} for rid in ids]
        self.delay_sec = delay_sec
        self.events: list[tuple] = []
        self.log = _Signal(self.events)
        self.chapter_succeeded = _Signal(self.events)
        self.progress = _Signal(self.events)
        self._running = True
        self._fail = set(fail_ids)
        self._stop_during_wait = stop_during_wait

    def _check(self):
        if not self._running:
            raise InterruptedError("Остановлено")

    def msleep(self, milliseconds):
        self.events.append(("sleep", milliseconds))
        if self._stop_during_wait:
            self._running = False

    def _reupload(self, page, payload, *, position, total):
        rid = payload["rulate_chapter_id"]
        self.events.append(("chapter", rid))
        if rid in self._fail:
            raise RuntimeError("Отклонено")
        return {"rulate_chapter_id": rid}


def _events(worker, kind):
    return [event for event in worker.events if event[0] == kind]


def test_wait_is_inserted_only_between_chapters():
    worker = _FakeWorker([1, 2, 3], delay_sec=0.3)
    result = worker._reupload_many(object())
    assert result["rulate_chapter_ids"] == [1, 2, 3]
    assert not result["failed_chapters"]
    assert _events(worker, "chapter") == [("chapter", 1), ("chapter", 2), ("chapter", 3)]
    assert _events(worker, "sleep") == [("sleep", 100)] * 6  # 300 ms between 1-2 and 2-3
    chapters_and_waits = [event[0] for event in worker.events if event[0] in {"sleep", "chapter"}]
    assert chapters_and_waits == ["chapter", "sleep", "sleep", "sleep", "chapter", "sleep", "sleep", "sleep", "chapter"]


def test_wait_also_applies_after_a_failed_chapter():
    worker = _FakeWorker([1, 2], delay_sec=0.2, fail_ids=(1,))
    result = worker._reupload_many(object())
    assert [item["rulate_chapter_id"] for item in result["failed_chapters"]] == [1]
    assert result["rulate_chapter_ids"] == [2]
    assert _events(worker, "sleep") == [("sleep", 100), ("sleep", 100)]


def test_zero_wait_does_not_sleep():
    worker = _FakeWorker([1, 2], delay_sec=0.0)
    worker._reupload_many(object())
    assert not _events(worker, "sleep")


def test_stop_interrupts_wait_without_starting_next_chapter():
    worker = _FakeWorker([1, 2], delay_sec=1.0, stop_during_wait=True)
    with pytest.raises(InterruptedError):
        worker._reupload_many(object())
    assert _events(worker, "chapter") == [("chapter", 1)]
    assert len(_events(worker, "sleep")) == 1


def test_dialog_runtime_controller_and_new_publisher_all_pass_selected_delay():
    dialog = (ROOT / "projects/ui/file_reupload.py").read_text(encoding="utf8")
    runtime = (ROOT / "ui/main_window/rulate.py").read_text(encoding="utf8")
    controller = (ROOT / "publishing/chapter_maintenance.py").read_text(encoding="utf8")
    assert 'QDoubleSpinBox' in dialog
    assert 'self.reupload_delay_spin.setRange(0.0, 60.0)' in dialog
    assert 'self.reupload_delay_spin.setSingleStep(0.1)' in dialog
    assert 'def confirmed_delay_sec(' in dialog
    assert '"project_card.reupload.delay_sec": float(self.reupload_delay_spin.value())' in dialog
    assert 'delay_sec = mapping.confirmed_delay_sec()' in runtime
    assert '"delay_sec": delay_sec' in runtime
    assert 'delay_sec=float(data.get("delay_sec", 0.5))' in runtime
    assert 'delay_sec=float(pending.get("delay_sec", 0.5))' in runtime
    assert 'project_id=pid, delay_sec=delay_sec, ad_pool=ad_pool' in controller
