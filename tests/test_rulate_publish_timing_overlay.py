"""Offline regression checks for long pauses and paced project-card publishing."""
from __future__ import annotations

import ast
import sys
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep

import pytest


ROOT = Path(__file__).resolve().parents[1] / 'src'
sys.path.insert(0, str(ROOT))
from full_cycle_app.publishing.pacing import spread_publish_deadline  # noqa: E402


def _worker_methods():
    # Extract the two pure event-control methods without importing PyQt6/Playwright.
    path = ROOT / 'full_cycle_app/publishing/worker.py'
    tree = ast.parse(path.read_text(encoding='utf-8'))
    cls = next(item for item in tree.body if isinstance(item, ast.ClassDef) and item.name == 'VisualChapterUploadWorker')
    nodes = [n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name in {'stop', '_wait_for_publish_slot'}]
    ns = {}
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(path), 'exec'), ns)
    return ns


class _Status:
    def __init__(self):
        self.values = []

    def emit(self, *args):
        self.values.append(args)


class _Worker:
    stop = _worker_methods()['stop']
    _wait_for_publish_slot = _worker_methods()['_wait_for_publish_slot']

    def __init__(self):
        self.is_running = True
        self._stop_event = Event()
        self.status_signal = _Status()


def test_ten_chapters_across_two_hours_leave_last_slot_for_finishing():
    starts = [spread_publish_deadline(100.0, n, 10, 7200.0) for n in range(10)]
    assert starts == pytest.approx([100 + 720 * n for n in range(10)])
    assert starts[-1] == pytest.approx(6580.0)
    assert starts[0] == 100.0


def test_one_chapter_does_not_wait_two_hours():
    assert spread_publish_deadline(100.0, 0, 1, 7200.0) == 100.0


@pytest.mark.parametrize('slot,total,duration', [(-1, 3, 100), (3, 3, 100), (0, 0, 100), (0, 1, -1)])
def test_invalid_schedule_is_rejected(slot, total, duration):
    with pytest.raises(ValueError):
        spread_publish_deadline(100.0, slot, total, duration)


def test_multi_hour_wait_can_be_stopped_immediately():
    worker = _Worker()
    result = []
    thread = Thread(target=lambda: result.append(worker._wait_for_publish_slot(7200, chapter_index=2)))
    thread.start()
    sleep(0.03)
    worker.stop()
    thread.join(timeout=1.0)
    assert not thread.is_alive(), 'stop must wake a long wait'
    assert result == [False]
    assert not worker.is_running
    assert any('Chrome остаётся открытым' in msg for msg, _ in worker.status_signal.values)


def test_overdue_slot_begins_without_waiting_again():
    worker = _Worker()
    before = monotonic()
    assert worker._wait_for_publish_slot(-500.0, chapter_index=3)
    assert monotonic() - before < 0.1
    assert worker.status_signal.values == []


def test_overlay_wires_ui_controller_and_one_persistent_chrome_context():
    shell = (ROOT / 'full_cycle_app/projects/ui/card/shell.py').read_text(encoding='utf-8')
    misc = (ROOT / 'full_cycle_app/projects/ui/card/misc.py').read_text(encoding='utf-8')
    window = (ROOT / 'full_cycle_app/ui/main_window/publishing.py').read_text(encoding='utf-8')
    controller = (ROOT / 'full_cycle_app/publishing/controller.py').read_text(encoding='utf-8')
    worker = (ROOT / 'full_cycle_app/publishing/worker.py').read_text(encoding='utf-8')
    assert 'publish_delay_spin.setRange(0.0, 60.0)' not in shell
    assert 'publish_delay_spin.setRange(0.0, 31_536_000.0)' in shell
    assert '"Равномерно за период", "spread"' in shell
    assert '"project_card.publish.timing_mode"' in misc
    assert '"spread_duration_sec": float(self.publish_duration_hours_spin.value()) * 3600.0' in misc
    assert 'spread_duration_sec=spread_duration_sec' in window
    assert 'spread_duration_sec=float(request.spread_duration_sec) if schedule_mode == "spread" else 0.0' in controller
    assert 'spread_publish_deadline(' in worker
    assert 'with managed_browser_profile(self.profile_path, account_id, headless=False) as (ctx, page):' in worker
    assert 'self._stop_event.wait(max(0.0, seconds))' in worker
    assert 'self.msleep(int(self.delay_sec * 1000))' not in worker
