"""Qt runtime widget inventory and explicit main-window layout contract checks."""
from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractButton, QAbstractItemView, QCheckBox, QLabel, QSplitter, QTabWidget, QWidget,
)


def text(widget):
    if isinstance(widget, (QLabel, QAbstractButton)):
        return widget.text()
    return None


def geometry(widget, root):
    pos = widget.mapTo(root, widget.rect().topLeft()) if widget is not root else widget.rect().topLeft()
    return [pos.x(), pos.y(), widget.width(), widget.height()]


def margins(layout):
    m = layout.contentsMargins()
    return [m.left(), m.top(), m.right(), m.bottom()]


def direct_layout(layout, refs):
    result = []
    for index in range(layout.count()):
        item = layout.itemAt(index)
        widget = item.widget()
        if widget is not None:
            result.append([refs.get(id(widget), "label" if isinstance(widget, QLabel) else type(widget).__name__), text(widget)])
        elif item.spacerItem() is not None:
            result.append(["stretch", None])
        elif item.layout() is not None:
            result.append(["layout", None])
        else:
            raise AssertionError("unrecognized Qt layout item")
    return result


def compare_items(actual, expected):
    assert len(actual) == len(expected), (actual, expected)
    for (a_key, a_label), (e_key, e_label) in zip(actual, expected):
        assert a_key == e_key, (actual, expected)
        if e_label is not None:
            assert a_label == e_label, (a_key, a_label, e_label)


def table_contract(table):
    model = table.model()
    header = table.horizontalHeader()
    return {
        "headers": [model.headerData(i, Qt.Orientation.Horizontal) for i in range(model.columnCount())],
        "hidden_columns": [i for i in range(model.columnCount()) if table.isColumnHidden(i)],
        "resize_modes": [header.sectionResizeMode(i).name for i in range(model.columnCount())],
        "widths": [table.columnWidth(i) for i in range(model.columnCount())],
        "selection": table.selectionMode().name,
        "selection_behavior": table.selectionBehavior().name,
        "edit_triggers": table.editTriggers().name,
        "sort_column": header.sortIndicatorSection(),
        "sort_order": header.sortIndicatorOrder().name,
        "sorting": table.isSortingEnabled(),
        "vertical_header_visible": not table.verticalHeader().isHidden(),
        "alternating_rows": table.alternatingRowColors(),
        "rows": model.rowCount(),
    }


def check_table(table, spec):
    actual = table_contract(table)
    for key in ("headers", "hidden_columns", "selection", "selection_behavior", "edit_triggers", "sort_column", "sort_order"):
        if key in spec:
            assert actual[key] == spec[key], (key, actual[key], spec[key])
    expected = spec["resize_modes"]
    if isinstance(expected, dict):
        for index, mode in expected.items():
            assert actual["resize_modes"][int(index)] == mode, (index, actual)
    else:
        assert actual["resize_modes"] == expected, actual
    assert actual["alternating_rows"] and not actual["vertical_header_visible"], actual
    return actual


def ref_map(*objects):
    # The original has a backward-compatibility alias for the active filter.
    # Preserve the first (canonical) attribute instead of overwriting it.
    refs = {}
    for obj in objects:
        for name, value in vars(obj).items():
            if isinstance(value, QWidget):
                refs.setdefault(id(value), name)
    return refs


def verify_main(window, contract):
    root = window.centralWidget().layout()
    assert window.windowTitle() == contract["window"]["title"]
    assert margins(root) == contract["window"]["root_margins"]
    assert root.spacing() == contract["window"]["root_spacing"]
    tabs = window.main_tabs
    assert [tabs.tabText(i) for i in range(tabs.count())] == contract["window"]["top_tabs"]
    pane = tabs.widget(1)
    assert margins(pane.layout()) == contract["window"]["account_tab_margins"]
    splitter = pane.layout().itemAt(0).widget()
    assert isinstance(splitter, QSplitter) and splitter.orientation().name == contract["window"]["splitter_orientation"]
    assert splitter.count() == 2 and splitter.widget(0) is window.accounts_widget
    account = window.accounts_widget
    assert [account.minimumWidth(), account.maximumWidth()] == contract["window"]["account_panel_width"]
    refs = ref_map(window, account)
    spec = contract["account_panel"]
    assert margins(account.layout()) == spec["margins"] and account.layout().spacing() == spec["spacing"]
    assert account.layout().itemAt(0).widget().text() == spec["title"]
    compare_items(direct_layout(account.layout().itemAt(1).layout(), refs), spec["actions"] + [["stretch", None]])
    assert account.layout().itemAt(2).widget() is account.table
    panel = splitter.widget(1)
    spec_projects = contract["projects"]
    assert margins(panel.layout()) == spec_projects["panel_margins"] and panel.layout().spacing() == spec_projects["panel_spacing"]
    compare_items(direct_layout(panel.layout().itemAt(0).layout(), refs), spec_projects["toolbar"])
    compare_items(direct_layout(panel.layout().itemAt(1).layout(), refs), spec_projects["bulk_toolbar"])
    assert panel.layout().itemAt(2).widget() is window.projects_table
    assert window.settings_button.minimumWidth() == window.settings_button.maximumWidth() == spec_projects["settings_width"]
    assert window.progress.minimumWidth() == window.progress.maximumWidth() == spec_projects["progress_width"]
    assert window.claim_legacy_project_button.isHidden()
    assert window.progress.isHidden()
    assert all(getattr(window, key).isChecked() for key in ("project_filter_active", "project_filter_completed", "project_filter_archive"))
    return {"splitter_sizes": splitter.sizes(), "accounts": check_table(account.table, spec), "projects": check_table(window.projects_table, spec_projects)}


def widget_record(widget, root, refs):
    entry = {
        "id": refs.get(id(widget)), "class": type(widget).__name__,
        "text": text(widget), "object_name": widget.objectName(),
        "rect": geometry(widget, root), "visible": widget.isVisible(), "enabled": widget.isEnabled(),
        "minimum": [widget.minimumWidth(), widget.minimumHeight()],
        "maximum": [widget.maximumWidth(), widget.maximumHeight()],
        "tooltip": widget.toolTip(),
    }
    if isinstance(widget, QCheckBox):
        entry["checked"] = widget.isChecked()
    if isinstance(widget, QAbstractItemView):
        entry["table"] = table_contract(widget) if hasattr(widget, "horizontalHeader") and widget.model() is not None else None
    if isinstance(widget, QTabWidget):
        entry["tabs"] = [widget.tabText(i) for i in range(widget.count())]
        entry["current_tab"] = widget.currentIndex()
    return entry


def snapshot(root):
    # The profile is synthetic and isolated. No model payloads, line-edit
    # contents or browser data are included in this structural inventory.
    refs = ref_map(root, getattr(root, "accounts_widget", root))
    return {
        "title": root.windowTitle(),
        "size": [root.width(), root.height()],
        "device_pixel_ratio": root.devicePixelRatioF(),
        "widgets": [
            widget_record(w, root, refs)
            for w in root.findChildren(QWidget)
            if w.isVisible() or id(w) in refs
        ],
    }
