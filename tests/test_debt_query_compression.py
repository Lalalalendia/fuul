from source_contracts import read_feature_source
import ast
import sqlite3
from pathlib import Path


TASK_MANAGER = Path("src/full_cycle_app/translation/gemini/core/task_manager.py")
REQUEST_PACKING = Path("src/full_cycle_app/translation/gemini/core/request_packing.py")


def _function_node(name: str) -> ast.FunctionDef:
    # Возвращает AST нужной функции без импорта PyQt runtime-модуля.
    tree = ast.parse(read_feature_source(TASK_MANAGER))
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    raise AssertionError(f"Функция {name} не найдена")


def _sql_constant(function_name: str, marker: str) -> str:
    # Извлекает production SQL по устойчивому marker для функциональной проверки SQLite.
    node = _function_node(function_name)
    for item in ast.walk(node):
        if isinstance(item, ast.Constant) and isinstance(item.value, str) and marker in item.value:
            return item.value
    raise AssertionError(f"SQL marker {marker!r} не найден в {function_name}")


def _debt_db() -> sqlite3.Connection:
    # Создает минимальную debt-таблицу для проверки production aggregate/claim SQL.
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE translation_debts (
            debt_id TEXT PRIMARY KEY,
            parent_task_id TEXT NOT NULL,
            debt_kind TEXT NOT NULL,
            job_id TEXT NOT NULL DEFAULT '',
            chapter_path TEXT NOT NULL DEFAULT '',
            payload_json TEXT NOT NULL DEFAULT '{}',
            source_chars INTEGER NOT NULL DEFAULT 0,
            result_json TEXT,
            status TEXT NOT NULL,
            worker_id TEXT,
            attempts INTEGER NOT NULL DEFAULT 0,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL DEFAULT 0,
            error TEXT
        )
        """
    )
    conn.executemany(
        "INSERT INTO translation_debts (debt_id, parent_task_id, debt_kind, source_chars, status, created_at) VALUES (?, ?, ?, ?, ?, ?)",
        [
            ("d1", "p1", "missing", 100, "pending", 2.0),
            ("d2", "p1", "missing", 50, "in_progress", 3.0),
            ("d3", "p2", "alignment", 75, "pending", 4.0),
            ("d4", "p3", "missing", 25, "pending", 1.0),
        ],
    )
    return conn


def test_translation_debt_schema_materializes_source_chars_and_backfills_legacy_snapshots() -> None:
    # Защищает additive migration recovery DB и запись char-cost рядом с payload_json.
    text = read_feature_source(TASK_MANAGER)
    schema = text.split("def _create_schema", 1)[1].split("def clear_glossary_results", 1)[0]
    defer = text.split("def defer_task_for_translation_debt", 1)[1].split("def has_pending_translation_debt", 1)[0]
    assert "source_chars INTEGER NOT NULL DEFAULT 0" in schema
    assert "ALTER TABLE translation_debts ADD COLUMN source_chars" in schema
    assert "_translation_debt_source_chars(payload)" in schema
    assert "_translation_debt_source_chars(payload)" in defer
    assert "payload_json, source_chars, status" in defer


def test_translation_debt_summary_uses_sql_aggregates_without_payload_decode() -> None:
    # Защищает summary hot path от полного SELECT payload_json + json.loads каждого debt row.
    text = read_feature_source(TASK_MANAGER)
    summary = text.split("def translation_debt_summary", 1)[1].split("def claim_translation_debt_pack", 1)[0]
    assert "SELECT parent_task_id, debt_kind, payload_json" not in summary
    assert "json.loads" not in summary
    assert "SUM(source_chars)" in summary
    assert "GROUP BY debt_kind, status" in summary
    assert "GROUP BY parent_task_id" in summary


def test_translation_debt_summary_sql_preserves_counts_chars_and_closable_parents() -> None:
    # Проверяет production SQL на mixed pending/in-progress debt и parent completion semantics.
    kind_sql = _sql_constant("translation_debt_summary", "GROUP BY debt_kind, status")
    parent_sql = _sql_constant("translation_debt_summary", "SELECT COUNT(*) AS parent_count")
    with _debt_db() as conn:
        kind_rows = conn.execute(kind_sql).fetchall()
        parent = conn.execute(parent_sql).fetchone()
    metrics = {(row["debt_kind"], row["status"]): (row["debt_count"], row["source_chars"]) for row in kind_rows}
    assert metrics == {
        ("alignment", "pending"): (1, 75),
        ("missing", "in_progress"): (1, 50),
        ("missing", "pending"): (2, 125),
    }
    assert int(parent["parent_count"]) == 3
    assert int(parent["closable_parent_count"]) == 2


def test_claim_translation_debt_pack_uses_one_parent_group_query_and_materialized_cost() -> None:
    # Защищает claim от correlated COUNT и per-row COUNT/json decode до выбора pack-а.
    text = read_feature_source(TASK_MANAGER)
    claim = text.split("def claim_translation_debt_pack", 1)[1].split("def release_translation_debt_pack", 1)[0]
    assert "WITH active_parent_counts AS" in claim
    assert "GROUP BY parent_task_id" in claim
    assert "row['source_chars']" in claim
    assert "SELECT COUNT(*) FROM translation_debts WHERE parent_task_id = ?" not in claim
    selection = claim.split("for row in rows:", 1)[1].split("for row in selected_rows:", 1)[0]
    assert "json.loads" not in selection


def test_claim_parent_group_sql_returns_unresolved_count_once_per_row() -> None:
    # Проверяет production CTE ordering и unresolved_count без N+1 запросов.
    claim_sql = _sql_constant("claim_translation_debt_pack", "WITH active_parent_counts AS")
    with _debt_db() as conn:
        rows = conn.execute(claim_sql).fetchall()
    assert [(row["debt_id"], row["unresolved_count"]) for row in rows] == [
        ("d4", 1),
        ("d3", 1),
        ("d1", 2),
    ]


def test_debt_work_item_prefers_materialized_source_chars() -> None:
    # Защищает request packer от повторного расчета уже materialized char-cost.
    text = REQUEST_PACKING.read_text(encoding="utf-8")
    block = text.split("def debt_work_item", 1)[1].split("def work_value", 1)[0]
    assert "row.get('source_chars')" in block
