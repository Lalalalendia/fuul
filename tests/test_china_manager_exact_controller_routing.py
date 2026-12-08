from __future__ import annotations

import subprocess
import sys
import textwrap


def test_controller_routes_family_away_from_chunk_worker() -> None:
    script = textwrap.dedent(
        r'''
        import sys, types, tempfile
        from pathlib import Path
        from types import SimpleNamespace

        class _Signal:
            def connect(self, *_args, **_kwargs): pass
            def emit(self, *_args, **_kwargs): pass

        class _QObject:
            def __init__(self, *_args, **_kwargs): pass
            def moveToThread(self, *_args, **_kwargs): pass
            def deleteLater(self): pass

        class _QThread(_QObject):
            def __init__(self, *_args, **_kwargs):
                super().__init__()
                self.started = _Signal()
                self.finished = _Signal()
            def start(self): pass
            def quit(self): pass
            def isRunning(self): return False

        def _pyqt_signal(*_args, **_kwargs): return _Signal()
        def _pyqt_slot(*_args, **_kwargs):
            def decorate(fn): return fn
            return decorate

        pyqt6 = types.ModuleType('PyQt6')
        qtcore = types.ModuleType('PyQt6.QtCore')
        qtcore.QObject = _QObject
        qtcore.QThread = _QThread
        qtcore.pyqtSignal = _pyqt_signal
        qtcore.pyqtSlot = _pyqt_slot
        pyqt6.QtCore = qtcore
        sys.modules['PyQt6'] = pyqt6
        sys.modules['PyQt6.QtCore'] = qtcore

        from full_cycle_app.sources.parsers.controller import SourceParserController
        from full_cycle_app.sources.china.worker import ChinaBookTextParseWorker
        from full_cycle_app.sources.parsers.chunked_parse_worker import ChunkedChinaBookTextParseWorker

        class _Diagnostics:
            def record(self, *_args, **_kwargs): pass

        def choose(domain):
            ctl = SourceParserController(
                db_path=Path(tempfile.mkdtemp()) / 'db.sqlite3',
                diagnostics=_Diagnostics(),
            )
            ctl._request = SimpleNamespace(
                domain=domain,
                start_chapter_index=1,
                end_chapter_index=10,
                profile_dir='profile',
                chrome_exe='',
            )
            ctl._book_id = 1
            ctl._record = lambda *_args, **_kwargs: None
            ctl._start_parse()
            return ctl._parse_worker

        for domain in ('101kks.com', '101kanshu.com', 'twkan.com', 'twbook.cc'):
            worker = choose(domain)
            assert isinstance(worker, ChinaBookTextParseWorker), (domain, type(worker))
            assert not isinstance(worker, ChunkedChinaBookTextParseWorker), (domain, type(worker))

        worker = choose('greatlyname.com')
        assert isinstance(worker, ChunkedChinaBookTextParseWorker), type(worker)
        '''
    )
    completed = subprocess.run(
        [sys.executable, "-c", script],
        text=True,
        capture_output=True,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
