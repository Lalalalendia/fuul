"""Feature-aware source views for headless UI contract tests.

A subset of UI contract tests intentionally avoids importing Qt-heavy modules.  The
helper exposes the source that owns one feature contract: its public facade, composed
action providers, and small companion models.  Tests therefore do not depend on the
old monolithic file layout or on transitional ``*_parts`` packages.
"""
from __future__ import annotations

import ast
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]

_SPLITS: dict[str, tuple[str, ...]] = {
    "src/full_cycle_app/ui/main_window/window.py": (
        "src/full_cycle_app/ui/main_window/shell.py",
        "src/full_cycle_app/ui/main_window/accounts.py",
        "src/full_cycle_app/ui/main_window/full_sync.py",
        "src/full_cycle_app/ui/main_window/source_discovery.py",
        "src/full_cycle_app/ui/main_window/account_sync.py",
        "src/full_cycle_app/ui/main_window/projects.py",
        "src/full_cycle_app/ui/main_window/translation_setup.py",
        "src/full_cycle_app/ui/main_window/automation.py",
        "src/full_cycle_app/ui/main_window/translation.py",
        "src/full_cycle_app/ui/main_window/sources.py",
        "src/full_cycle_app/ui/main_window/rulate.py",
        "src/full_cycle_app/ui/main_window/publishing.py",
        "src/full_cycle_app/ui/main_window/maintenance.py",
    ),
    "src/full_cycle_app/storage/store.py": (
        "src/full_cycle_app/storage/database.py",
        "src/full_cycle_app/storage/schema.py",
        "src/full_cycle_app/accounts/repository.py",
        "src/full_cycle_app/projects/repository.py",
        "src/full_cycle_app/rulate/repository.py",
        "src/full_cycle_app/advertising/repository.py",
        "src/full_cycle_app/rulate/source_repository.py",
        "src/full_cycle_app/sources/repository.py",
        "src/full_cycle_app/translation/repository.py",
        "src/full_cycle_app/quality/repository.py",
        "src/full_cycle_app/publishing/repository.py",
        "src/full_cycle_app/translation/glossary/repository.py",
        "src/full_cycle_app/translation/usage_repository.py",
        "src/full_cycle_app/statistics/repository.py",
        "src/full_cycle_app/advertising/analytics_repository.py",
        "src/full_cycle_app/automation/repository.py",
    ),
    "src/full_cycle_app/projects/ui/dialogs.py": (
        "src/full_cycle_app/projects/ui/card/shell.py",
        "src/full_cycle_app/projects/ui/card/source_toc.py",
        "src/full_cycle_app/projects/ui/card/rulate_toc.py",
        "src/full_cycle_app/projects/ui/card/glossary.py",
        "src/full_cycle_app/projects/ui/card/translation.py",
        "src/full_cycle_app/projects/ui/card/publishing.py",
        "src/full_cycle_app/projects/ui/card/misc.py",
    ),
    "src/full_cycle_app/translation/ui/editor/window.py": (
        "src/full_cycle_app/translation/ui/editor/shell.py",
        "src/full_cycle_app/translation/ui/editor/navigation.py",
        "src/full_cycle_app/translation/ui/editor/editing.py",
        "src/full_cycle_app/translation/ui/editor/search_replace_actions.py",
        "src/full_cycle_app/translation/ui/editor/qc.py",
        "src/full_cycle_app/translation/ui/editor/persistence.py",
    ),
    "src/full_cycle_app/translation/controller.py": (
        "src/full_cycle_app/translation/lifecycle.py",
        "src/full_cycle_app/translation/preparation.py",
        "src/full_cycle_app/translation/glossary_controller.py",
        "src/full_cycle_app/translation/execution.py",
        "src/full_cycle_app/translation/retry.py",
    ),
    "src/full_cycle_app/quality/service.py": (
        "src/full_cycle_app/quality/core.py",
        "src/full_cycle_app/quality/structure.py",
        "src/full_cycle_app/quality/terminology.py",
        "src/full_cycle_app/quality/reporting.py",
    ),
    "src/full_cycle_app/translation/gemini/core/worker_helpers/taskers/epub_chunk_processor.py": (
        "src/full_cycle_app/translation/gemini/core/worker_helpers/taskers/epub_chunk/coverage.py",
        "src/full_cycle_app/translation/gemini/core/worker_helpers/taskers/epub_chunk/units.py",
        "src/full_cycle_app/translation/gemini/core/worker_helpers/taskers/epub_chunk/translation.py",
        "src/full_cycle_app/translation/gemini/core/worker_helpers/taskers/epub_chunk/repair.py",
        "src/full_cycle_app/translation/gemini/core/worker_helpers/taskers/epub_chunk/provider.py",
    ),
    "src/full_cycle_app/translation/gemini/utils/settings.py": (
        "src/full_cycle_app/translation/gemini/utils/settings_store/persistence.py",
        "src/full_cycle_app/translation/gemini/utils/settings_store/keys.py",
        "src/full_cycle_app/translation/gemini/utils/settings_store/projects.py",
        "src/full_cycle_app/translation/gemini/utils/settings_store/usage.py",
        "src/full_cycle_app/translation/gemini/utils/settings_store/presets.py",
    ),
    "src/full_cycle_app/translation/gemini/core/translation_engine.py": (
        "src/full_cycle_app/translation/gemini/core/engine/events.py",
        "src/full_cycle_app/translation/gemini/core/engine/planning.py",
        "src/full_cycle_app/translation/gemini/core/engine/session.py",
        "src/full_cycle_app/translation/gemini/core/engine/workers.py",
        "src/full_cycle_app/translation/gemini/core/engine/lifecycle.py",
    ),
    "src/full_cycle_app/translation/gemini/core/task_manager.py": (
        "src/full_cycle_app/translation/gemini/core/queue/recovery.py",
        "src/full_cycle_app/translation/gemini/core/queue/tasks.py",
        "src/full_cycle_app/translation/gemini/core/queue/glossary.py",
        "src/full_cycle_app/translation/gemini/core/queue/debt.py",
        "src/full_cycle_app/translation/gemini/core/queue/status.py",
        "src/full_cycle_app/translation/gemini/core/queue/snapshots.py",
    ),
    "src/full_cycle_app/statistics/ui/dashboard/widget.py": (
        "src/full_cycle_app/statistics/ui/dashboard/shell.py",
        "src/full_cycle_app/statistics/ui/dashboard/loading.py",
        "src/full_cycle_app/statistics/ui/dashboard/summary.py",
        "src/full_cycle_app/statistics/ui/dashboard/charts.py",
        "src/full_cycle_app/statistics/ui/dashboard/export.py",
    ),
}

_COMPANIONS: dict[str, tuple[str, ...]] = {
    "src/full_cycle_app/ui/main_window/window.py": (
        "src/full_cycle_app/projects/ui/table_model.py",
        "src/full_cycle_app/projects/ui/status.py",
    ),
    "src/full_cycle_app/storage/store.py": (
        "src/full_cycle_app/storage/primitives.py",
    ),
    "src/full_cycle_app/projects/ui/dialogs.py": (
        "src/full_cycle_app/projects/ui/card/view_helpers.py",
        "src/full_cycle_app/projects/ui/card/glossary_selection.py",
        "src/full_cycle_app/projects/ui/card/chapter_selection.py",
        "src/full_cycle_app/projects/ui/card/toc_models.py",
        "src/full_cycle_app/projects/ui/card/add_dialogs.py",
    ),
    "src/full_cycle_app/translation/ui/editor/window.py": (
        "src/full_cycle_app/translation/ui/editor/model.py",
        "src/full_cycle_app/translation/ui/editor/qc_worker.py",
        "src/full_cycle_app/translation/ui/editor/search_replace.py",
    ),
    "src/full_cycle_app/quality/service.py": (
        "src/full_cycle_app/quality/rules.py",
    ),
    "src/full_cycle_app/translation/gemini/core/worker_helpers/taskers/epub_chunk_processor.py": (
        "src/full_cycle_app/translation/gemini/core/worker_helpers/taskers/epub_chunk/coverage.py",
        "src/full_cycle_app/translation/gemini/core/worker_helpers/taskers/epub_chunk/units.py",
        "src/full_cycle_app/translation/gemini/core/worker_helpers/taskers/epub_chunk/translation.py",
        "src/full_cycle_app/translation/gemini/core/worker_helpers/taskers/epub_chunk/repair.py",
        "src/full_cycle_app/translation/gemini/core/worker_helpers/taskers/epub_chunk/provider.py",
    ),
    "src/full_cycle_app/translation/gemini/utils/settings.py": (
        "src/full_cycle_app/translation/gemini/utils/settings_store/persistence.py",
        "src/full_cycle_app/translation/gemini/utils/settings_store/keys.py",
        "src/full_cycle_app/translation/gemini/utils/settings_store/projects.py",
        "src/full_cycle_app/translation/gemini/utils/settings_store/usage.py",
        "src/full_cycle_app/translation/gemini/utils/settings_store/presets.py",
    ),
    "src/full_cycle_app/translation/gemini/core/translation_engine.py": (
        "src/full_cycle_app/translation/gemini/core/engine/events.py",
        "src/full_cycle_app/translation/gemini/core/engine/planning.py",
        "src/full_cycle_app/translation/gemini/core/engine/session.py",
        "src/full_cycle_app/translation/gemini/core/engine/workers.py",
        "src/full_cycle_app/translation/gemini/core/engine/lifecycle.py",
    ),
    "src/full_cycle_app/translation/gemini/core/task_manager.py": (
        "src/full_cycle_app/translation/gemini/core/queue/recovery.py",
        "src/full_cycle_app/translation/gemini/core/queue/tasks.py",
        "src/full_cycle_app/translation/gemini/core/queue/glossary.py",
        "src/full_cycle_app/translation/gemini/core/queue/debt.py",
        "src/full_cycle_app/translation/gemini/core/queue/status.py",
        "src/full_cycle_app/translation/gemini/core/queue/snapshots.py",
    ),
    "src/full_cycle_app/statistics/ui/dashboard/widget.py": (
        "src/full_cycle_app/statistics/ui/dashboard/formatting.py",
    ),
}


def _relative_key(path: Path) -> str:
    try:
        return path.resolve().relative_to(_ROOT.resolve()).as_posix()
    except ValueError:
        return path.as_posix().lstrip("./")


def _method_source(module_path: Path) -> str:
    text = module_path.read_text(encoding="utf-8")
    lines = text.splitlines(keepends=True)
    tree = ast.parse(text)
    cls = next(node for node in tree.body if isinstance(node, ast.ClassDef))
    chunks: list[str] = []
    for node in cls.body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        starts = [node.lineno, *(item.lineno for item in node.decorator_list)]
        chunks.append("".join(lines[min(starts) - 1 : node.end_lineno]))
        chunks.append("\n")
    return "".join(chunks)


def read_feature_source(path: str | Path) -> str:
    path = Path(path)
    if not path.is_absolute():
        path = _ROOT / path
    text = path.read_text(encoding="utf-8")
    modules = _SPLITS.get(_relative_key(path))
    key = _relative_key(path)
    if not modules:
        return text
    virtual = text.rstrip() + "\n\n" + "".join(_method_source(_ROOT / item) for item in modules)
    for item in _COMPANIONS.get(key, ()):
        companion = (_ROOT / item).read_text(encoding="utf-8")
        companion = companion.replace("from __future__ import annotations\n", "", 1)
        virtual += "\n\n" + companion
    return virtual
