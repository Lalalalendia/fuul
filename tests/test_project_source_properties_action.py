from source_contracts import read_feature_source
import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PROJECT_DIALOGS = ROOT / "src" / "full_cycle_app" / "projects" / "ui" / "dialogs.py"
MAIN_WINDOW = ROOT / "src" / "full_cycle_app" / "ui" / "main_window" / "window.py"


def test_project_card_has_source_from_book_properties_action() -> None:
    # Защищает кнопку, которая собирает ссылку на оригинал из свойств текущей книги Rulate.
    card = read_feature_source(PROJECT_DIALOGS)
    main = read_feature_source(MAIN_WINDOW)
    assert 'QPushButton("🔎 Из свойств книги")' in card
    assert "source_properties_requested = pyqtSignal(int)" in card
    assert "self.source_properties_requested.emit(self._project_id)" in card
    assert "dialog.source_properties_requested.connect(self._scan_rulate_project_source)" in main


def test_project_source_properties_limits_discovery_to_current_project() -> None:
    # Проверяет AST-контракт: current project передаётся discovery worker как единственный project_id.
    tree = ast.parse(read_feature_source(MAIN_WINDOW))
    method = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "_scan_rulate_project_source"
    )
    calls = [
        node
        for node in ast.walk(method)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "_scan_rulate_account_sources"
    ]
    assert len(calls) == 1
    keyword = next(item for item in calls[0].keywords if item.arg == "project_ids")
    assert isinstance(keyword.value, ast.List)
    assert len(keyword.value.elts) == 1
    assert isinstance(keyword.value.elts[0], ast.Name)
    assert keyword.value.elts[0].id == "pid"


def test_account_source_discovery_forwards_optional_project_filter_to_worker() -> None:
    # Защищает переиспользование одного worker для аккаунта целиком и одной выбранной книги.
    main = read_feature_source(MAIN_WINDOW)
    method = main.split("def _scan_rulate_account_sources", 1)[1].split("def _scan_rulate_project_source", 1)[0]
    assert "project_ids: list[int] | None = None" in main
    assert "project_ids=project_ids" in method
