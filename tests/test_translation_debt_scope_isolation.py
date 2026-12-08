from __future__ import annotations
from source_contracts import read_feature_source

import json
from pathlib import Path

import pytest

from full_cycle_app.translation.gemini.api.errors import ProvenanceConflictError
from full_cycle_app.translation.gemini.core.request_packing import (
    PackingBudget,
    RequestPack,
    build_debt_pack_prompt,
    debt_scope_hash,
    debt_work_item,
    pack_work_items,
    parse_debt_pack_response,
)


TASK_MANAGER = Path("src/full_cycle_app/translation/gemini/core/task_manager.py")


def _row(payload: dict | None = None) -> dict:
    # Строит durable debt row с полным ownership context без зависимости от TaskManager runtime.
    return {
        "debt_id": "d1",
        "parent_task_id": "parent-1",
        "debt_kind": "missing",
        "job_id": "j0",
        "chapter_path": "chapter-10.xhtml",
        "payload": dict(payload or {"atom_ids": ["000001"], "source_texts": ["原文"]}),
        "source_chars": 2,
        "created_at": 1.0,
    }


def test_debt_scope_hash_is_stable_across_mutable_target_context() -> None:
    # Scope fingerprint должен зависеть от owner/source, но не инвалидироваться после соседнего target repair.
    base = {"atom_ids": ["000001"], "source_texts": ["原文"], "left_target_context": "Старый сосед", "current_translation": "Старый"}
    changed = dict(base, left_target_context="Новый сосед", current_translation="Новый")
    first = debt_scope_hash("parent-1", "j0", "chapter.xhtml", base)
    second = debt_scope_hash("parent-1", "j0", "chapter.xhtml", changed)
    assert first == second
    assert first != debt_scope_hash("parent-1", "j0", "other.xhtml", base)
    assert first != debt_scope_hash("parent-1", "j0", "chapter.xhtml", dict(base, source_texts=["Другой исходник"]))


def test_legacy_debt_gets_in_memory_scope_hash_without_breaking_resume() -> None:
    # Старый snapshot без scope_hash остается совместимым и получает deterministic provenance перед provider call.
    item = debt_work_item(_row(), now=2.0)
    assert item.payload["scope_version"] == 1
    assert item.payload["scope_hash"] == debt_scope_hash("parent-1", "j0", "chapter-10.xhtml", item.payload)


def test_tampered_durable_debt_scope_fails_before_provider_call() -> None:
    # Любое несоответствие сохраненного source fingerprint блокируется как internal invariant до repair request.
    payload = {"atom_ids": ["000001"], "source_texts": ["原文"], "scope_hash": "bad"}
    with pytest.raises(ProvenanceConflictError, match="INTERNAL_SCOPE_MISMATCH"):
        debt_work_item(_row(payload), now=2.0)



def test_cross_chapter_debts_keep_one_shared_provider_pack() -> None:
    # Сохраняет экономию RPD: разные главы одной recovery kind остаются независимыми items внутри одного RequestPack.
    first = debt_work_item(_row(), now=2.0)
    second_row = _row()
    second_row.update({"debt_id": "d2", "parent_task_id": "parent-2", "chapter_path": "chapter-11.xhtml"})
    second_row["payload"] = {"atom_ids": ["000001"], "source_texts": ["另一个原文"]}
    second = debt_work_item(second_row, now=2.0)
    packs = pack_work_items([first, second], PackingBudget(max_jobs=8, max_source_chars=1000, max_expected_output_chars=4000, max_atoms=20))
    assert len(packs) == 1
    assert [item.work_id for item in packs[0].items] == ["d1", "d2"]
    assert [item.job_id for item in packs[0].items] == ["j0", "j0"]


def test_debt_prompt_uses_only_debt_id_as_transport_identity() -> None:
    # Cross-chapter batching сохраняется, но повторяющийся local j0 больше не отправляется модели как router key.
    item = debt_work_item(_row(), now=2.0)
    pack = RequestPack("p1", "missing", [item], item.source_chars, item.expected_output_chars)
    prompt = build_debt_pack_prompt(pack)
    jobs = json.loads(prompt.split("REPAIR_JOBS_JSON:\n", 1)[1])
    assert jobs[0]["debt_id"] == "d1"
    assert "job_id" not in jobs[0]
    assert "scope_hash" not in jobs[0]


def test_debt_result_carries_local_scope_hash_for_commit_guard() -> None:
    # Accepted result переносит только локально вычисленный scope hash, а не значение из model response.
    item = debt_work_item(_row(), now=2.0)
    pack = RequestPack("p1", "missing", [item], item.source_chars, item.expected_output_chars)
    raw = json.dumps({"debt_id": "d1", "segments": [{"covers": ["000001"], "translation": "Перевод."}]}, ensure_ascii=False)
    accepted, errors = parse_debt_pack_response(raw, pack)
    assert errors == {}
    assert accepted["d1"]["scope_hash"] == item.payload["scope_hash"]


def test_task_manager_commits_scope_mismatch_as_terminal_failure() -> None:
    # Защищает DB boundary от превращения internal provenance corruption в три платных repair retry.
    text = read_feature_source(TASK_MANAGER)
    block = text.split("def complete_translation_debt_pack", 1)[1].split("def get_translation_debt_results", 1)[0]
    assert "result_scope_hash != expected_scope_hash" in block
    assert "INTERNAL_SCOPE_MISMATCH: debt result provenance" in block
    assert "error_text.startswith('INTERNAL_SCOPE_MISMATCH')" in block


def test_fair_worker_claim_limit_preserves_short_queue_for_all_selected_keys() -> None:
    from full_cycle_app.translation.gemini.core.request_packing import fair_worker_claim_limit

    # Реальный diagnostics2: 7 chapter tasks, 3 selected keys, per-worker hard concurrency=5.
    # Старый worker мог claim-нуть 5 сразу; fair share оставляет работу второму/третьему worker.
    assert fair_worker_claim_limit(5, 3, 7) == 3
    assert fair_worker_claim_limit(5, 3, 4) == 2
    assert fair_worker_claim_limit(5, 3, 1) == 1
    assert fair_worker_claim_limit(5, 1, 7) == 5
