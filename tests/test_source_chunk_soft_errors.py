from __future__ import annotations

import sys
import types
from types import SimpleNamespace


class _Signal:
    def __init__(self, *_args, **_kwargs) -> None:
        self._callbacks = []

    def connect(self, callback) -> None:
        self._callbacks.append(callback)

    def emit(self, *args) -> None:
        for callback in list(self._callbacks):
            callback(*args)


class _QObject:
    def __init__(self, parent=None) -> None:
        self.parent = parent


def _pyqt_slot(*_args, **_kwargs):
    def decorator(fn):
        return fn
    return decorator


if "PyQt6.QtCore" not in sys.modules:
    qtcore = types.ModuleType("PyQt6.QtCore")
    qtcore.QObject = _QObject
    qtcore.pyqtSignal = lambda *_args, **_kwargs: _Signal()
    qtcore.pyqtSlot = _pyqt_slot
    pyqt6 = types.ModuleType("PyQt6")
    pyqt6.QtCore = qtcore
    sys.modules["PyQt6"] = pyqt6
    sys.modules["PyQt6.QtCore"] = qtcore

from full_cycle_app.sources.parsers import chunked_parse_worker as worker_module


def test_soft_chapter_errors_do_not_stop_later_chunks(tmp_path, monkeypatch) -> None:
    entries = [
        {"chapter_index": 1, "chapter_title": "第1章", "chapter_url": "https://101kks.com/txt/1/1.html"},
        {"chapter_index": 2, "chapter_title": "第2章", "chapter_url": "https://101kks.com/txt/1/2.html"},
    ]

    class _Db:
        def __init__(self, _path):
            pass

        def get_book_toc_entries(self, _book_id):
            return list(entries)

        def close(self):
            pass

    class _Http:
        def close(self):
            pass

    class _Session:
        def __init__(self, **_kwargs):
            self.page = object()

        def start(self, ui_log_fn=None):
            pass

        def close(self):
            pass

        def terminate_browser_process(self):
            pass

    site = SimpleNamespace(domain="101kks.com")
    selectors = SimpleNamespace(content_css=["#txtcontent"], max_pages=1)
    plan = SimpleNamespace(
        site=site,
        selectors=selectors,
        transport_order=(worker_module.BROWSER_NAV,),
        http_timeout_sec=20,
        browser_timeout_sec=45,
    )

    calls: list[int] = []

    def _parse(entries, **_kwargs):
        chapter_index = int(entries[0]["chapter_index"])
        calls.append(chapter_index)
        if chapter_index == 1:
            return {
                "pages": [],
                "error_count": 1,
                "stopped": False,
                "removed_adjacent_duplicate_count": 0,
                "skipped_duplicate_count": 0,
            }
        return {
            "pages": [],
            "error_count": 0,
            "stopped": False,
            "removed_adjacent_duplicate_count": 0,
            "skipped_duplicate_count": 0,
        }

    monkeypatch.setattr(worker_module, "ChineseProjectsDatabase", _Db)
    monkeypatch.setattr(worker_module, "SourceHttpTransport", _Http)
    monkeypatch.setattr(worker_module, "SafeManagerExternalChromeSession", _Session)
    monkeypatch.setattr(worker_module, "build_chapter_execution_plan", lambda *_args, **_kwargs: plan)
    monkeypatch.setattr(worker_module, "parse_china_text_continuous", _parse)

    worker = worker_module.ChunkedChinaBookTextParseWorker(
        tmp_path / "source.sqlite3",
        book_id=1,
        profile_dir=str(tmp_path / "profile"),
        chunk_count=2,
    )
    results: list[dict] = []
    logs: list[str] = []
    worker.finished.connect(results.append)
    worker.log.connect(logs.append)

    worker.run()

    assert calls == [1, 2]
    assert results
    result = results[-1]
    assert result["completed_chunks"] == 2
    assert result["chunk_count"] == 2
    assert result["progress"] == 100
    assert result["error_count"] == 1
    assert result["blocked"] is False
    assert any("soft errors 1/2" in line and "continue with later chunks" in line for line in logs)
