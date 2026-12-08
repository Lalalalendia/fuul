"""Boosty book-row status comes from the same project fields as the main table."""
from __future__ import annotations

from pathlib import Path

from full_cycle_app.boosty.manager import boosty_book_color_kind
from full_cycle_app.storage.store import ProjectStore


def test_boosty_list_uses_project_lifecycle_and_updates_after_change(tmp_path):
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        account_a = store.add_account(login="alpha", site_user_id=11001)
        account_b = store.add_account(login="beta", site_user_id=11002)
        active = store.add_project(
            rulate_book_id=451, rulate_url="https://tl.rulate.ru/book/451",
            title_ru="Active", account_id=account_a,
        )
        completed = store.add_project(
            rulate_book_id=452, rulate_url="https://tl.rulate.ru/book/452",
            title_ru="Completed", account_id=account_a,
        )
        archive = store.add_project(
            rulate_book_id=453, rulate_url="https://tl.rulate.ru/book/453",
            title_ru="Archive", account_id=account_b,
        )
        store.set_project_lifecycle_status(completed, "completed")
        store.set_project_lifecycle_status(archive, "archive")

        rows = {row["project_id"]: row for row in store.list_boosty_book_summaries()}
        assert set(rows) == {active, completed, archive}
        assert {pid: boosty_book_color_kind(row) for pid, row in rows.items()} == {
            active: "active", completed: "completed", archive: "archive",
        }
        for pid, row in rows.items():
            assert row["lifecycle_status"] == store.get_project_list_row(pid)["lifecycle_status"]
            assert "stage" in row and "status" in row

        assert {r["project_id"] for r in store.list_boosty_book_summaries(account_a)} == {
            active, completed,
        }
        assert {r["project_id"] for r in store.list_boosty_book_summaries(account_b)} == {archive}

        # No old summary cache should keep a stale color after an edit in the main UI.
        store.set_project_lifecycle_status(active, "completed")
        fresh = {r["project_id"]: r for r in store.list_boosty_book_summaries()}
        assert boosty_book_color_kind(fresh[active]) == "completed"
    finally:
        store.close()


def test_live_translation_has_same_priority_as_main_project_table(tmp_path):
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        aid = store.add_account(login="alpha", site_user_id=994)
        pid = store.add_project(
            rulate_book_id=120, rulate_url="https://tl.rulate.ru/book/120",
            title_ru="Book", account_id=aid,
        )
        store.set_project_lifecycle_status(pid, "completed")
        with store._lock, store._conn:
            store._conn.execute(
                "UPDATE projects SET stage=?, status=? WHERE id=?",
                ("translator", "translation_running", pid),
            )
        row = store.list_boosty_book_summaries(aid)[0]
        assert row["lifecycle_status"] == "completed"
        assert boosty_book_color_kind(row) == "translation"

        with store._lock, store._conn:
            store._conn.execute(
                "UPDATE projects SET stage=?, status=? WHERE id=?",
                ("translator", "translation_ready", pid),
            )
        assert boosty_book_color_kind(store.list_boosty_book_summaries(aid)[0]) == "completed"
    finally:
        store.close()


def test_boosty_table_reuses_main_palette_and_colors_all_columns():
    root = Path(__file__).resolve().parents[1] / "src" / "full_cycle_app"
    manager = (root / "boosty" / "manager_ui.py").read_text(encoding="utf-8")
    main = (root / "projects" / "ui" / "table_model.py").read_text(encoding="utf-8")
    assert '"active": QColor("#e9f7ea")' in main
    assert '"completed": QColor("#e8f1fb")' in main
    assert '"archive": QColor("#eeeeee")' in main
    assert "ProjectTableModel._LIFECYCLE_COLORS.get(color_kind)" in manager
    assert "boosty_book_color_kind(book)" in manager
    assert "item.setBackground(QBrush(row_color))" in manager
    assert "self.books.setItem(i, col, item)" in manager
    assert "_LIFECYCLE_LABELS.get(lifecycle, lifecycle)" in manager
    assert 'QColor("#fff4cc")' in manager


def test_boosty_widget_row_color_logic_without_qt_runtime():
    """Execute the actual row-builder method with a small Qt API stand-in."""
    import ast
    from types import SimpleNamespace

    ui_file = Path(__file__).resolve().parents[1] / "src/full_cycle_app/boosty/manager_ui.py"
    module = ast.parse(ui_file.read_text(encoding="utf-8"))
    manager_class = next(
        node for node in module.body
        if isinstance(node, ast.ClassDef) and node.name == "BoostyBookManagerWindow"
    )
    method_node = next(
        node for node in manager_class.body
        if isinstance(node, ast.FunctionDef) and node.name == "_on_books_loaded"
    )

    class FakeColor:
        def __init__(self, code):
            self.code = code

    class FakeBrush:
        def __init__(self, color):
            self.color = color

    class FakeItem:
        def __init__(self, text):
            self.text = text
            self.brush = None
            self.tooltip = ""
            self.user_data = None

        def setBackground(self, brush):
            self.brush = brush

        def setToolTip(self, value):
            self.tooltip = value

        def setData(self, _role, value):
            self.user_data = value

    class FakeTable:
        def __init__(self):
            self.rows = []

        def blockSignals(self, _value):
            pass

        def setRowCount(self, size):
            self.rows = [[None] * 5 for _ in range(size)]

        def setItem(self, row, col, item):
            self.rows[row][col] = item

        def isRowHidden(self, _row):
            return False

        def selectRow(self, _row):
            pass

    class FakeManager:
        _LIFECYCLE_COLORS = {
            "active": FakeColor("#e9f7ea"),
            "completed": FakeColor("#e8f1fb"),
            "archive": FakeColor("#eeeeee"),
        }

    fake_globals = {
        "QTableWidgetItem": FakeItem,
        "QColor": FakeColor,
        "QBrush": FakeBrush,
        "Qt": SimpleNamespace(ItemDataRole=SimpleNamespace(UserRole=1)),
        "ProjectTableModel": FakeManager,
        "boosty_book_color_kind": boosty_book_color_kind,
        "_LIFECYCLE_LABELS": {
            "active": "active", "completed": "completed", "archive": "archive",
        },
        "_STATUS_LABELS": {"translation_running": "translation_running"},
    }
    only_method = ast.Module(body=[method_node], type_ignores=[])
    exec(compile(ast.fix_missing_locations(only_method), str(ui_file), "exec"), fake_globals)

    class FakeWindow:
        _closing = False
        _book_request = 17
        _account_id = 1
        _rulate_account_id = 2
        _selected_project_id = 0

        def __init__(self):
            self.books = FakeTable()
            self.account_status = SimpleNamespace(setText=lambda _value: None)
            self.account_combo = SimpleNamespace(currentText=lambda: "one")

        def _filter_books(self, **_kwargs):
            pass

        def _select_first_visible_book(self):
            pass

    data = [
        {"project_id": 1, "title": "A", "lifecycle_status": "active", "stage": "project"},
        {"project_id": 2, "title": "B", "lifecycle_status": "completed", "stage": "project"},
        {"project_id": 3, "title": "C", "lifecycle_status": "archive", "stage": "project"},
        {"project_id": 4, "title": "D", "lifecycle_status": "completed", "stage": "translator", "status": "translation_running"},
    ]
    for book in data:
        book.update(rulate_book_id=100, rulate_account="one", rulate_chapter_count=70 + book["project_id"], post_total=0, ready_parts=0, review_parts=0)
    window = FakeWindow()
    fake_globals["_on_books_loaded"](window, 17, 1, 2, data)
    for row, expected in enumerate(("#e9f7ea", "#e8f1fb", "#eeeeee", "#fff4cc")):
        assert {item.brush.color.code for item in window.books.rows[row]} == {expected}
        assert window.books.rows[row][0].user_data == row + 1
        assert window.books.rows[row][1].text == str(data[row]["rulate_chapter_count"])
        assert data[row]["title"] in window.books.rows[row][0].tooltip
