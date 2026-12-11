"""Capture the real frozen Python UI on a disposable offline Windows profile."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
import traceback

out = Path(sys.argv[1]).resolve()
out.mkdir(parents=True, exist_ok=True)
root = Path(os.environ["FULL_CYCLE_DATA_DIR"]).resolve()
assert root.name == "data" and not root.exists(), "GUI reference requires an empty isolated data path"
assert Path.cwd().resolve() == root.parent, "run only from the isolated profile directory"


def deny_external(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.gethostbyname",
                 "socket.sendto", "subprocess.Popen", "os.system", "os.startfile"}:
        raise PermissionError("offline GUI reference denies " + event)


sys.addaudithook(deny_external)
from PyQt6.QtCore import QTimer, Qt, QT_VERSION_STR, PYQT_VERSION_STR
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QMainWindow
from full_cycle_app.app.main import main
from gui_reference_inventory import inventory
from gui_reference_layout import snapshot, verify_main

contract = json.loads(Path(__file__).with_name("gui_main_contract.json").read_text(encoding="utf-8"))
app = QApplication([sys.argv[0]])
state = {"status": "NOT_RUN", "qt": QT_VERSION_STR, "pyqt": PYQT_VERSION_STR,
         "platform": app.platformName(), "sqlite": sqlite3.sqlite_version,
         "python": sys.version, "screens": [], "checks": []}


def write_json(name, data):
    (out / name).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def wait_for(predicate, description):
    until = time.monotonic() + 10
    while not predicate():
        if time.monotonic() >= until:
            raise AssertionError("GUI timeout: " + description)
        QTest.qWait(25)


def capture(name, widget):
    QTest.qWait(100)
    assert widget.isVisible(), name
    png = out / (name + ".png")
    assert widget.grab().save(str(png)), "screenshot failed"
    manifest = snapshot(widget)
    manifest["image_sha256"] = hashlib.sha256(png.read_bytes()).hexdigest()
    write_json(name + ".json", manifest)
    state["screens"].append({"name": name, "size": manifest["size"], "sha256": manifest["image_sha256"]})


def click_tab(window, index):
    tab_bar = window.main_tabs.tabBar()
    QTest.mouseClick(tab_bar, Qt.MouseButton.LeftButton, pos=tab_bar.tabRect(index).center())
    wait_for(lambda: window.main_tabs.currentIndex() == index, "tab " + str(index))


def seed(window):
    store = window._project_store
    a = store.add_account(login="reference-a", site_user_id=900000001)
    b = store.add_account(login="reference-b", site_user_id=900000002)
    store.update_account_auth(a, success=True)
    for book_id, title, lifecycle, owner, count in [
        (900001, "Эталон: активная книга", "active", a, 17),
        (900002, "Эталон: завершённая книга", "completed", a, 80),
        (900003, "Эталон: архивная книга", "archive", a, 0),
        (900004, "Эталон: второй аккаунт", "active", b, 5),
    ]:
        project = store.add_project(rulate_book_id=book_id, rulate_url=f"https://tl.rulate.ru/book/{book_id}",
                                    title_ru=title, account_id=owner, rulate_chapter_count=count)
        store.set_project_lifecycle_status(project, lifecycle)
    window._reload_accounts()
    return a, b


def click_account(window, account_id, rows):
    widget = window.accounts_widget
    table = widget.table
    for i in range(table.rowCount()):
        if int(table.item(i, widget.COL_ID).text()) == account_id:
            item = table.item(i, widget.COL_LOGIN)
            QTest.mouseClick(table.viewport(), Qt.MouseButton.LeftButton, pos=table.visualItemRect(item).center())
            break
    else:
        raise AssertionError("synthetic account missing")
    wait_for(lambda: widget.selected_account_id() == account_id
             and window._account_projects_loaded_id == account_id
             and window._projects_model.rowCount() == rows, "account project load")


def main_scenarios(window):
    assert window.main_tabs.currentIndex() == contract["window"]["initial_tab"]
    capture("main_00_books_empty", window)
    click_tab(window, 1)
    state["main_contract"] = verify_main(window, contract)
    capture("main_01_accounts_empty", window)
    for index, name in [(2, "main_02_erolate_empty"), (3, "main_03_network_empty")]:
        click_tab(window, index)
        capture(name, window)
    click_tab(window, 1)
    a, b = seed(window)
    click_account(window, a, 3)
    capture("main_04_accounts_fixture", window)
    QTest.mouseClick(window.project_filter_archive, Qt.MouseButton.LeftButton)
    wait_for(lambda: window._projects_model.rowCount() == 2, "archive filter")
    assert not window.project_filter_archive.isChecked()
    capture("main_05_archive_hidden", window)
    QTest.mouseClick(window.project_filter_archive, Qt.MouseButton.LeftButton)
    wait_for(lambda: window._projects_model.rowCount() == 3, "archive filter restored")
    click_account(window, b, 1)
    capture("main_06_second_account", window)
    click_account(window, a, 3)
    window.resize(1440, 900)
    capture("main_07_accounts_wide", window)
    state["checks"].extend(["four_real_tabs", "main_layout_contract", "account_switch", "archive_filter"])
    from full_cycle_app.accounts.ui.rulate import AddRulateAccountDialog
    dialog = AddRulateAccountDialog(window)
    dialog.show()
    capture("dialog_01_add_account", dialog)
    dialog.reject()
    assert window._project_store.list_accounts() and len(window._project_store.list_accounts()) == 2
    state["checks"].append("account_dialog_cancel_no_account_created")
    from gui_reference_card import capture_card
    capture_card(window, a, capture, wait_for, state)


def inspect():
    try:
        windows = [w for w in app.topLevelWidgets() if isinstance(w, QMainWindow) and w.isVisible()]
        assert len(windows) == 1 and app.activeModalWidget() is None
        window = windows[0]
        screen = window.screen()
        state["screen"] = {"name": screen.name(), "dpi": screen.logicalDotsPerInch(),
                           "size": [screen.size().width(), screen.size().height()],
                           "font": app.font().toString(), "style": app.style().objectName()}
        assert (root / "projects.sqlite3").is_file()
        # This is layout evidence, not periodic source collection/backup acceptance.
        window._source_monitor_timer.stop()
        main_scenarios(window)
        write_json("source-window-inventory.json", inventory(root.parent / "src" / "full_cycle_app"))
        window.close()
        assert not window.isVisible(), "window refused to close"
        state["status"] = "OBSERVED_PYTHON_GUI_REFERENCE"
    except Exception:
        state.update(status="FAIL", traceback=traceback.format_exc())
    finally:
        app.quit()


QTimer.singleShot(2200, inspect)
try:
    code = main()
    state["main_exit"] = code
    assert code == 0 and state["status"] == "OBSERVED_PYTHON_GUI_REFERENCE", state
finally:
    write_json("gui-reference.json", state)
