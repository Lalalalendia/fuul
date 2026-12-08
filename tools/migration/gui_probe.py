"""Real Python entrypoint + Qt event loop on disposable empty data; no live service actions."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import traceback

out = Path(sys.argv[1]).resolve()
out.mkdir(parents=True, exist_ok=True)
root = Path(os.environ["FULL_CYCLE_DATA_DIR"]).resolve()
assert root.name == "data" and not root.exists(), "GUI probe requires empty isolated data path"

def deny_external(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.gethostbyname",
                 "socket.sendto", "subprocess.Popen", "os.system", "os.startfile"}:
        raise PermissionError("offline GUI probe denies " + event)

sys.addaudithook(deny_external)
from PyQt6.QtCore import QTimer, QT_VERSION_STR, PYQT_VERSION_STR
from PyQt6.QtWidgets import QApplication, QMainWindow, QTabWidget
from full_cycle_app.app.main import main

app = QApplication([sys.argv[0]])
state = {"status": "NOT_RUN", "qt": QT_VERSION_STR, "pyqt": PYQT_VERSION_STR,
         "platform": app.platformName(), "sqlite": sqlite3.sqlite_version}
def inspect():
    try:
        windows = [w for w in app.topLevelWidgets() if isinstance(w, QMainWindow) and w.isVisible()]
        assert len(windows) == 1, "expected exactly one visible main window"
        window = windows[0]
        assert window.windowTitle() == "Full Cycle App", window.windowTitle()
        assert app.activeModalWidget() is None, "unexpected modal dialog"
        tabs = [{"count": t.count(), "labels": [t.tabText(i) for i in range(t.count())]}
                for t in window.findChildren(QTabWidget)]
        assert any(t["count"] > 0 for t in tabs), "no real tabs found"
        assert (root / "projects.sqlite3").is_file(), "projects database not created"
        assert window.grab().save(str(out / "window.png")), "screenshot failed"
        state.update(status="OBSERVED_GUI_START", title=window.windowTitle(), tabs=tabs)
        window.close()
        if window.isVisible():
            raise AssertionError("window refused to close")
    except Exception:
        state.update(status="FAIL", traceback=traceback.format_exc())
    finally:
        app.quit()

QTimer.singleShot(2200, inspect)
try:
    code = main()
    state["main_exit"] = code
    assert code == 0 and state["status"] == "OBSERVED_GUI_START", state
finally:
    (out / "gui-probe.json").write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
