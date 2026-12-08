import ast
from pathlib import Path


CONTROLLER_PATH = Path(__file__).resolve().parents[1] / "src" / "full_cycle_app" / "sources" / "parsers" / "controller.py"


def _controller_class() -> ast.ClassDef:
    # Возвращает AST SourceParserController без импорта PyQt6 в тестовой среде.
    tree = ast.parse(CONTROLLER_PATH.read_text(encoding="utf-8"))
    return next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "SourceParserController")


def _method(name: str) -> ast.FunctionDef:
    # Находит конкретный метод controller-а для проверки orchestration boundary.
    controller = _controller_class()
    return next(node for node in controller.body if isinstance(node, ast.FunctionDef) and node.name == name)


def test_parse_flow_is_kept_in_controller():
    # Защищает подготовленный ChinaBookTextParseWorker flow от случайного удаления.
    controller = _controller_class()
    method_names = {node.name for node in controller.body if isinstance(node, ast.FunctionDef)}

    assert "_start_parse" in method_names
    assert "_on_parse_finished" in method_names
    assert "_on_parse_failed" in method_names
    assert "_after_parse_thread_finished" in method_names


def test_catalog_completion_does_not_auto_start_parse():
    # Проверяет, что первый цикл останавливается после TOC и не вызывает _start_parse автоматически.
    method = _method("_after_scan_thread_finished")
    called_attributes = {
        node.func.attr
        for node in ast.walk(method)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }

    assert "_resolve_book_id" in called_attributes
    assert "_finish_catalog_cycle" in called_attributes
    assert "_start_parse" not in called_attributes


def test_catalog_uses_http_first_batch_boundary():
    # Проверяет, что одиночный catalog использует общий HTTP-first transport с donor browser fallback.
    source = CONTROLLER_PATH.read_text(encoding="utf-8")

    assert "SourceCatalogBatchWorker" in source
    assert "SourceCatalogScanWorker" not in source
    assert '"fetch_mode": "http_first"' in source


def test_text_parse_has_separate_public_entrypoint() -> None:
    # Проверяет, что сбор текста запускается отдельно по готовому TOC и не требует повторного catalog scan.
    controller = _controller_class()
    method_names = {node.name for node in controller.body if isinstance(node, ast.FunctionDef)}
    assert "start_parse" in method_names
    method = _method("start_parse")
    called_attributes = {
        node.func.attr
        for node in ast.walk(method)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    }
    assert "_start_parse" in called_attributes
    assert "_start_scan" not in called_attributes
