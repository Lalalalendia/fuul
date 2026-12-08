from __future__ import annotations

from pathlib import Path

from full_cycle_app.sources.parsers.http_transport import SourceHttpTransport, SourceTransportStopped


class _Clock:
    def __init__(self) -> None:
        self.now = 100.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        value = max(0.0, float(seconds))
        self.sleeps.append(value)
        self.now += value


class _Session:
    def __init__(self) -> None:
        self.headers = {}
        self.calls = 0

    def get(self, *_args, **_kwargs):
        self.calls += 1
        raise AssertionError("request must not start after stop during pacing")

    def close(self) -> None:
        return None


def test_http_pacing_wait_is_interrupted_quickly_by_stop_flag() -> None:
    clock = _Clock()
    logs: list[str] = []
    session = _Session()
    transport = SourceHttpTransport(session, log_fn=logs.append)
    transport._sleep = clock.sleep
    transport._monotonic = clock.monotonic
    transport._next_allowed_at["timotxt.com"] = 115.0
    transport.set_stop_flag(lambda: clock.now >= 100.25)

    try:
        transport.fetch("https://www.timotxt.com/2010493463/10.html")
    except SourceTransportStopped:
        pass
    else:
        raise AssertionError("stop must interrupt the rate-limit wait")

    assert session.calls == 0
    assert sum(clock.sleeps) <= 0.31
    assert any("wait interrupted by stop" in row for row in logs)


def test_manual_source_text_ui_and_timestamp_contracts_are_present() -> None:
    root = Path(__file__).resolve().parents[1] / "src" / "full_cycle_app"
    shell = (root / "projects" / "ui" / "card" / "shell.py").read_text(encoding="utf-8")
    dialogs = (root / "projects" / "ui" / "dialogs.py").read_text(encoding="utf-8")
    editor = (root / "sources" / "ui" / "chapter_editor.py").read_text(encoding="utf-8")
    project_logs = (root / "projects" / "ui" / "card" / "logs.py").read_text(encoding="utf-8")
    projects_actions = (root / "ui" / "main_window" / "projects.py").read_text(encoding="utf-8")

    assert 'QPushButton("Ручной текст")' in shell
    assert "manual_source_text_requested = pyqtSignal(object)" in dialogs
    assert "class ManualSourceChapterEditorDialog" in editor
    assert "from full_cycle_app.sources.ui.chapter_editor import (\n    ManualSourceChapterEditorDialog," in projects_actions
    assert "save_source_chapters(" in editor
    assert "save_source_chapter_edit(" in editor
    assert 'self.raw_log.appendPlainText(f"[{_timestamp()}] {raw}")' in project_logs


def test_active_http_request_returns_control_quickly_after_stop() -> None:
    import time

    class SlowResponse:
        status_code = 200
        headers = {}
        url = 'https://example.test/chapter'
        text = '<html><body>ok</body></html>'

        def raise_for_status(self) -> None:
            return None

    class SlowSession:
        def __init__(self) -> None:
            self.headers = {}
            self.calls = 0

        def get(self, *_args, **_kwargs):
            self.calls += 1
            time.sleep(1.5)
            return SlowResponse()

        def close(self) -> None:
            return None

    logs: list[str] = []
    session = SlowSession()
    transport = SourceHttpTransport(session, log_fn=logs.append)
    started = time.monotonic()
    transport.set_stop_flag(lambda: time.monotonic() - started >= 0.15)

    try:
        transport.fetch('https://example.test/chapter', timeout_sec=5)
    except SourceTransportStopped:
        pass
    else:
        raise AssertionError('stop must detach an already active HTTP request')

    elapsed = time.monotonic() - started
    assert session.calls == 1
    assert elapsed < 0.55
    assert any('active request detached by stop' in row for row in logs)
