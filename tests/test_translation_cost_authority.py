from source_contracts import read_feature_source
from pathlib import Path


ENGINE = Path("src/full_cycle_app/translation/gemini/core/translation_engine.py")
WORKERS = Path("src/full_cycle_app/translation/gemini/core/workers.py")
TASK_MANAGER = Path("src/full_cycle_app/translation/gemini/core/task_manager.py")


def test_preflight_materializes_per_task_request_costs_in_queue() -> None:
    # Защищает единственный authority: engine preflight считает cost и сохраняет его рядом с task ID.
    engine = read_feature_source(ENGINE)
    estimate = engine.split("def _estimate_translation_request_plan", 1)[1].split("def _effective_rpd_limit", 1)[0]
    preflight = engine.split("def _build_rpd_budget_preflight", 1)[1].split("def _request_usage_snapshot", 1)[0]
    manager = read_feature_source(TASK_MANAGER)
    assert "request_costs" in estimate
    assert "tuple(costs)" in estimate
    assert "set_task_request_costs" in preflight
    assert "estimated_request_cost INTEGER NOT NULL DEFAULT 1" in manager
    assert "ALTER TABLE tasks ADD COLUMN estimated_request_cost" in manager
    assert "def set_task_request_costs" in manager


def test_worker_budget_hot_path_does_not_reopen_or_reparse_epub_for_cost() -> None:
    # Защищает worker scheduler от повторного ZIP/HTML/unit-count расчета после preflight.
    workers = WORKERS.read_text(encoding="utf-8")
    budget = workers.split("def _new_translation_budget_status", 1)[1].split("def _debt_packing_budget", 1)[0]
    loop = workers.split("async def _async_processing_loop", 1)[1].split("def check_session", 1)[0]
    assert "def _translation_request_cost" not in workers
    assert "zipfile.ZipFile" not in workers
    assert "estimate_translation_request_count" not in workers
    assert "process_body_tag" not in budget
    assert "base_request_cost = max(1, int(base_request_cost or 1))" in budget
    assert "get_next_task(self.worker_id, include_request_cost=True)" in loop
    assert "request_cost" in loop


def test_claim_returns_materialized_request_cost_without_changing_legacy_default_shape() -> None:
    # Защищает совместимость queue API: старые callers получают пару, worker может запросить тройку с cost.
    manager = read_feature_source(TASK_MANAGER)
    claim = manager.split("def get_next_task", 1)[1].split("def set_task_request_costs", 1)[0]
    assert "include_request_cost: bool = False" in claim
    assert "SELECT task_id, estimated_request_cost FROM tasks" in claim
    assert "if include_request_cost:" in claim
    assert "return task_for_work + (request_cost,)" in claim
    assert "return task_for_work" in claim


def test_rpd_plan_cache_reuses_cost_vector_for_new_task_ids() -> None:
    # Защищает cache от привязки cost к старым UUID: cached vector remap-ится на текущие task IDs по порядку.
    engine = read_feature_source(ENGINE)
    estimate = engine.split("def _estimate_translation_request_plan", 1)[1].split("def _effective_rpd_limit", 1)[0]
    assert "cached_costs = tuple(cached[2])" in estimate
    assert "for index, (task_id, _) in enumerate(task_infos or ())" in estimate
    assert "self._rpd_plan_cache[cache_key] = (int(total), tuple(errors), tuple(costs))" in estimate
