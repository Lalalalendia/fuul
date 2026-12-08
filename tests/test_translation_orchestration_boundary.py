from source_contracts import read_feature_source
import ast
from pathlib import Path


CONTROLLER = Path("src/full_cycle_app/translation/controller.py")
RUNTIME = Path("src/full_cycle_app/translation/runtime.py")


def _class(name: str) -> ast.ClassDef:
    # Возвращает класс translator adapter из AST без импорта PyQt/Gemini runtime в тесте.
    tree = ast.parse(read_feature_source(CONTROLLER))
    return next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == name)


def test_translator_uses_donor_task_preparer_and_engine_event_bus() -> None:
    # Защищает полный donor flow от замены прямым Gemini API/RawText shortcut.
    text = read_feature_source(CONTROLLER)
    assert "TaskPreparer" in text
    assert '"glossary_batch_task"' in text
    assert '"phase": "discovery"' in text
    assert '"start_session_requested"' in text
    assert "RawTextProcessor" not in text
    assert "GeminiApiHandler" not in text
    assert "execute_api_call" not in text


def test_translator_has_distinct_glossary_and_translation_sessions() -> None:
    # Проверяет явную phase-chain: сначала glossary, затем обычные EPUB payloads.
    controller = _class("GeminiTranslationController")
    methods = {node.name for node in controller.body if isinstance(node, ast.FunctionDef)}
    assert "_start_glossary_session" in methods
    assert "_prepare_translation_plan" in methods
    assert "_persist_glossary_result" in methods
    assert "_collect_translation_results" in methods


def test_runtime_bootstraps_original_queue_context_and_translation_engine() -> None:
    # Защищает bootstrap старого core: shared SQLite queue + ContextManager + TranslationEngine QThread.
    text = read_feature_source(RUNTIME)
    assert "ChapterQueueManager" in text
    assert "ContextManager" in text
    assert "TranslationEngine" in text
    assert "SHARED_DB_URI" in text
    assert "moveToThread" in text
    assert "os_patch.apply()" not in text


def test_glossary_only_routes_through_unified_semantic_preflight() -> None:
    # Explicit glossary generation must reuse the same context+terms extraction path as translation.
    text = read_feature_source(CONTROLLER)
    prepared = text.split("def _on_source_epub_prepared", 1)[1].split("def _task_sizes", 1)[0]
    assert "if self._glossary_only:" in prepared
    assert "self._start_chapter_context_prepare()" in prepared
    assert "self._start_glossary_session()" not in prepared
    assert "self._start_translation_prepare()" in prepared
    assert 'mode = "glossary-only" if self._glossary_only else "translation-only"' in text


def test_semantic_glossary_promotion_rebases_context_instead_of_second_model_pass() -> None:
    text = read_feature_source(CONTROLLER)
    persist = text.split("def _persist_semantic_preflight_glossary", 1)[1].split("def _processed_glossary_chapters_from_runtime", 1)[0]
    assert "promote_session_ledger_to_project_glossary" in persist
    assert "_rebase_chapter_contexts_to_glossary_hash" in persist
    assert "build_semantic" not in persist
    assert "execute_api_call" not in persist


def test_unified_semantic_processor_uses_explicit_semantic_preflight_request_role() -> None:
    processor = Path("src/full_cycle_app/translation/gemini/core/worker_helpers/taskers/chapter_context_processor.py").read_text(encoding="utf-8")
    api_base = Path("src/full_cycle_app/translation/gemini/api/base.py").read_text(encoding="utf-8")
    assert "request_role='semantic_preflight'" in processor
    assert "'semantic_preflight': 0.15" in api_base
