from __future__ import annotations

from pathlib import Path

import pytest

from full_cycle_app.common.qt_lifecycle import qt_call_or_default, qt_thread_is_running


class _DeletedQtWorker:
    def isRunning(self) -> bool:
        raise RuntimeError("wrapped C/C++ object of type RulateProfileBrowserWorker has been deleted")

    def extend_session(self) -> None:
        raise RuntimeError("wrapped C/C++ object of type RulateProfileBrowserWorker has been deleted")


class _BrokenWorker:
    def isRunning(self) -> bool:
        raise RuntimeError("unrelated runtime failure")


def test_deleted_qt_worker_is_treated_as_finished() -> None:
    worker = _DeletedQtWorker()
    assert qt_thread_is_running(worker) is False
    assert qt_call_or_default(worker, "extend_session", default="gone") == "gone"


def test_unrelated_runtime_error_is_not_swallowed() -> None:
    with pytest.raises(RuntimeError, match="unrelated runtime failure"):
        qt_thread_is_running(_BrokenWorker())


def test_manual_chrome_expiry_revalidates_worker_after_modal_dialog() -> None:
    source = (Path(__file__).resolve().parents[1] / "src/full_cycle_app/ui/main_window/account_sync.py").read_text(
        encoding="utf-8"
    )
    assert "QMessageBox.exec() runs a nested event loop" in source
    assert "self._profile_browser_workers.get(aid) is not worker or not qt_thread_is_running(worker)" in source
    assert 'qt_call_or_default(worker, "extend_session")' in source
    assert 'qt_call_or_default(worker, "stop", "ttl_declined")' in source


def test_chunk_parser_has_single_console_log_sink() -> None:
    source = (Path(__file__).resolve().parents[1] / "src/full_cycle_app/sources/parsers/chunked_parse_worker.py").read_text(
        encoding="utf-8"
    )
    log_method = source.split("    def _log(self, text: str) -> None:", 1)[1].split("    @pyqtSlot()", 1)[0]
    assert "self.log.emit" in log_method
    assert "print(" not in log_method
