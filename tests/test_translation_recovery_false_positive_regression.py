from __future__ import annotations

import json

from full_cycle_app.translation.gemini.core.request_packing import RequestPack, build_debt_pack_prompt, debt_work_item, parse_debt_pack_response
from full_cycle_app.translation.gemini.core.translation_units import CoverageMap, RenderDebt, SourceAtom, TargetSegment, _recovery_duplicate_debts
from full_cycle_app.translation.gemini.core.worker_helpers.taskers.epub_chunk.coverage import CoverageOperations


LEFT_TARGET = "Заметив, что Фьюри остаётся безучастным, Эндрю многозначительно посмотрел на Наташу. Мне довольно трудно объяснить вам, что именно информация — самая драгоценная вещь во Вселенной."
RIGHT_TARGET = "Мне на самом деле трудно объяснить вам, что информация — это самое ценное во Вселенной, — сказал Эндрю Наташе, заметив, что Фьюри остаётся безучастным."


def _debt_row() -> dict:
    # Строит missing debt с непустым source, чтобы punctuation-only repair не мог считаться переводом.
    return {
        "debt_id": "d1",
        "parent_task_id": "parent-d1",
        "debt_kind": "missing",
        "job_id": "j0",
        "chapter_path": "chapter.xhtml",
        "payload": {"atom_ids": ["000001"], "source_texts": ["这是一句需要翻译的正文。"]},
        "source_chars": 12,
        "created_at": 1.0,
    }


def test_debt_repair_pair_is_rechecked_for_source_incompatible_contamination() -> None:
    # diagnostics3 показал blind spot repair↔repair: два независимо принятых debt могли оставить один смысл дважды.
    atoms = (
        SourceAtom("j0", "000001", "完全不同的源文本甲", 0, chapter_id="chapter.xhtml", render_domain_id="d0", source_unit_id="u1"),
        SourceAtom("j0", "000002", "另一个无关的源文本乙", 1, chapter_id="chapter.xhtml", render_domain_id="d0", source_unit_id="u2"),
    )
    coverage = CoverageMap("j0", atoms, [
        TargetSegment("j0", "repair-s1", ("000001",), LEFT_TARGET, "debt_repair"),
        TargetSegment("j0", "repair-s2", ("000002",), RIGHT_TARGET, "debt_repair"),
    ], [])
    debts = _recovery_duplicate_debts(coverage)
    assert len(debts) == 1
    assert debts[0].reason == "adjacent_target_contamination_suspected"


def test_identical_target_is_allowed_when_source_repetition_is_identical() -> None:
    # Авторский повтор в source не должен превращаться в false-positive completeness debt.
    atoms = (
        SourceAtom("j0", "000001", "我信，当然信！", 0, chapter_id="chapter.xhtml", render_domain_id="d1", source_unit_id="u1"),
        SourceAtom("j0", "000002", "我信，当然信！", 1, chapter_id="chapter.xhtml", render_domain_id="d2", source_unit_id="u2"),
    )
    coverage = CoverageMap("j0", atoms, [
        TargetSegment("j0", "repair-s1", ("000001",), "Верю, конечно верю!", "debt_repair"),
        TargetSegment("j0", "repair-s2", ("000002",), "Верю, конечно верю!", "debt_repair"),
    ], [])
    assert _recovery_duplicate_debts(coverage) == []


def test_short_exact_duplicate_from_distinct_source_is_detected() -> None:
    # diagnostics3/ch141: короткое «Верю, конечно верю!» раньше было ниже 60-char threshold.
    atoms = (
        SourceAtom("j0", "000127", "你相信老师吗？", 0, chapter_id="chapter.xhtml", render_domain_id="d1", source_unit_id="u127"),
        SourceAtom("j0", "000128", "我信，当然信！", 1, chapter_id="chapter.xhtml", render_domain_id="d2", source_unit_id="u128"),
    )
    coverage = CoverageMap("j0", atoms, [
        TargetSegment("j0", "repair-s1", ("000127",), "Верю, конечно верю!", "debt_repair"),
        TargetSegment("j0", "repair-s2", ("000128",), "Верю, конечно верю!", "debt_repair"),
    ], [])
    debts = _recovery_duplicate_debts(coverage)
    assert len(debts) == 1
    assert debts[0].atom_ids == ("000127", "000128")


def test_short_attribution_word_order_spillover_is_detected() -> None:
    # diagnostics3/ch144: «кивнул Жирный монах» уже находилось в предыдущей реплике, repair вернул «Жирный монах кивнул».
    atoms = (
        SourceAtom("j0", "000004", "好！", 0, chapter_id="chapter.xhtml", render_domain_id="d4", source_unit_id="u4"),
        SourceAtom("j0", "000005", "胖和尚点头。", 1, chapter_id="chapter.xhtml", render_domain_id="d5", source_unit_id="u5"),
    )
    coverage = CoverageMap("j0", atoms, [
        TargetSegment("j0", "s4", ("000004",), "─ Договорились! ─ кивнул Жирный монах."),
        TargetSegment("j0", "s5", ("000005",), "Жирный монах кивнул.", "debt_repair"),
    ], [])
    debts = _recovery_duplicate_debts(coverage)
    assert len(debts) == 1
    assert debts[0].atom_ids == ("000004", "000005")


def test_missing_repair_rejects_punctuation_only_translation() -> None:
    # Не позволяет repair вернуть «─ ?» и закрыть missing debt результатом, который основной reconciler считает бессмысленным.
    work = debt_work_item(_debt_row(), now=2.0)
    pack = RequestPack("p1", "missing", [work], work.source_chars, work.expected_output_chars)
    raw = json.dumps({"debt_id": "d1", "segments": [{"covers": ["000001"], "translation": "─ ?"}]}, ensure_ascii=False)
    accepted, errors = parse_debt_pack_response(raw, pack)
    assert accepted == {}
    assert errors["d1"].startswith("MEANINGLESS_TRANSLATION")


def test_punctuation_only_source_accepts_punctuation_only_repair() -> None:
    # Source punctuation is content too: preserving an ellipsis must not create an endless fake missing debt.
    row = _debt_row()
    row["payload"] = {"atom_ids": ["000001"], "source_texts": ["……"]}
    row["source_chars"] = 2
    work = debt_work_item(row, now=2.0)
    pack = RequestPack("p-punctuation", "missing", [work], work.source_chars, work.expected_output_chars)
    raw = json.dumps({"debt_id": "d1", "segments": [{"covers": ["000001"], "translation": "…"}]}, ensure_ascii=False)
    accepted, errors = parse_debt_pack_response(raw, pack)
    assert set(accepted) == {"d1"}
    assert errors == {}


def test_debt_parser_salvages_adjacent_json_objects_without_newline() -> None:
    # Gemini occasionally emits two valid JSON objects as `}{`; both debts are still independently recoverable.
    first_row = _debt_row()
    first_row["debt_id"] = "d1"
    first_row["parent_task_id"] = "parent-d1"
    second_row = _debt_row()
    second_row["debt_id"] = "d2"
    second_row["parent_task_id"] = "parent-d2"
    first = debt_work_item(first_row, now=2.0)
    second = debt_work_item(second_row, now=2.0)
    pack = RequestPack("p-adjacent-json", "missing", [first, second], first.source_chars + second.source_chars, first.expected_output_chars + second.expected_output_chars)
    raw = (
        json.dumps({"debt_id": "d1", "segments": [{"covers": ["000001"], "translation": "Первый перевод."}]}, ensure_ascii=False)
        + json.dumps({"debt_id": "d2", "segments": [{"covers": ["000001"], "translation": "Второй перевод."}]}, ensure_ascii=False)
    )
    accepted, errors = parse_debt_pack_response(raw, pack)
    assert set(accepted) == {"d1", "d2"}
    assert errors == {}


def test_completeness_debt_uses_bounded_neighbor_stabilization_window() -> None:
    # Реальный chapter 135 показал цепочку narrow completeness repairs. После доказанного failure
    # сразу делаем соседние target segments editable, чтобы локальный semantic shift чинить одним окном.
    atoms = tuple(
        SourceAtom("j0", f"00000{index}", f"源文本{index}", index - 1, chapter_id="chapter.xhtml", render_domain_id=f"p:{index}", source_unit_id=f"u{index}")
        for index in range(1, 5)
    )
    coverage = CoverageMap("j0", atoms, [
        TargetSegment("j0", "s1", ("000001",), "Левый сосед."),
        TargetSegment("j0", "s2", ("000002",), "Слишком коротко.", "debt_repair"),
        TargetSegment("j0", "s3", ("000003",), "Правый сосед."),
        TargetSegment("j0", "s4", ("000004",), "Внешний контекст."),
    ], [])
    debt = RenderDebt(
        "completeness", "j0", ("000002",), ("源文本2",), "Слишком коротко.",
        "covered_render_domain_too_short:15/100",
    )
    jobs = CoverageOperations()._coverage_debt_jobs(coverage, [debt], "chapter.xhtml", root_request_id="root-1")
    assert len(jobs) == 1
    payload = jobs[0]["payload"]
    assert payload["atom_ids"] == ["000001", "000002", "000003"]
    assert payload["render_domain_ids"] == ["p:1", "p:2", "p:3"]
    assert payload["completeness_stabilization"]["original_atom_ids"] == ["000002"]
    assert payload["completeness_stabilization"]["added_atom_ids"] == ["000001", "000003"]
    assert payload["right_target_context"] == "Внешний контекст."


def test_recovery_parser_rejects_cross_render_domain_merge() -> None:
    # Expanded completeness window не должен снова породить тот же structural debt, который R15.1.3 убрал в first pass.
    row = _debt_row()
    row["debt_kind"] = "completeness"
    row["payload"] = {
        "atom_ids": ["000001", "000002"],
        "source_texts": ["源文本甲", "源文本乙"],
        "render_domain_ids": ["p:1", "p:2"],
    }
    work = debt_work_item(row, now=2.0)
    pack = RequestPack("p-dom", "completeness", [work], work.source_chars, work.expected_output_chars)
    raw = json.dumps({
        "debt_id": "d1",
        "segments": [{"covers": ["000001", "000002"], "translation": "Один общий перевод."}],
    }, ensure_ascii=False)
    accepted, errors = parse_debt_pack_response(raw, pack)
    assert accepted == {}
    assert errors["d1"].startswith("RENDER_DOMAIN_MERGE")
    prompt = build_debt_pack_prompt(pack)
    assert "render_domain_ids" in prompt
    assert "HARD DOM boundary" in prompt


def test_detected_adjacent_contamination_expands_to_outer_neighbor_segments() -> None:
    # Регрессия по механизму chapter 135: после одного принятого repair соседний старый target
    # может содержать тот же смысл. Duplicate detector находит пару, а R15.1.4 делает editable
    # и по одному внешнему target segment с обеих сторон, чтобы не чинить shift каскадом.
    atoms = tuple(
        SourceAtom(
            "j0", f"{index:06d}", f"完全不同的源文本{index}", index - 1,
            chapter_id="chapter.xhtml", render_domain_id=f"p:{index}", source_unit_id=f"u{index}",
        )
        for index in range(1, 5)
    )
    coverage = CoverageMap("j0", atoms, [
        TargetSegment("j0", "s1", ("000001",), "Внешний левый контекст."),
        TargetSegment("j0", "s2", ("000002",), LEFT_TARGET, "debt_repair"),
        TargetSegment("j0", "s3", ("000003",), RIGHT_TARGET, "translation"),
        TargetSegment("j0", "s4", ("000004",), "Внешний правый контекст."),
    ], [])

    debts = _recovery_duplicate_debts(coverage)
    assert len(debts) == 1
    assert debts[0].atom_ids == ("000002", "000003")
    assert debts[0].reason == "adjacent_target_contamination_suspected"

    jobs = CoverageOperations()._coverage_debt_jobs(
        coverage, debts, "chapter.xhtml", root_request_id="root-1"
    )
    assert len(jobs) == 1
    payload = jobs[0]["payload"]
    assert payload["atom_ids"] == ["000001", "000002", "000003", "000004"]
    assert payload["completeness_stabilization"]["original_atom_ids"] == ["000002", "000003"]
    assert payload["completeness_stabilization"]["added_atom_ids"] == ["000001", "000004"]


def test_missing_repair_rejects_short_attribution_already_in_left_neighbor() -> None:
    # diagnostics3/ch139: «бросил Юнь Фэн» был уже приклеен к предыдущей реплике, а missing repair повторил его.
    row = _debt_row()
    row["payload"] = {
        "atom_ids": ["000033"],
        "source_texts": ["云枫丢下一句。"],
        "left_source_context": "好，那我就再给你一点时间。",
        "left_target_context": "─ Что ж, дам тебе еще немного времени, ─ бросил Юнь Фэн.",
        "right_source_context": "",
        "right_target_context": "",
    }
    work = debt_work_item(row, now=2.0)
    pack = RequestPack("p-short-echo", "missing", [work], work.source_chars, work.expected_output_chars)
    raw = json.dumps({
        "debt_id": "d1",
        "segments": [{"covers": ["000033"], "translation": "─ бросил Юнь Фэн."}],
    }, ensure_ascii=False)
    accepted, errors = parse_debt_pack_response(raw, pack)
    assert accepted == {}
    assert errors["d1"].startswith("CONTEXT_ECHO")


def test_nearby_structural_debts_coalesce_into_one_phase_shift_window() -> None:
    # Близкие alignment debts не должны чиниться независимо, если между ними только один safe atom.
    atoms = tuple(
        SourceAtom(
            "j0", f"{index:06d}", f"源文本{index}", index - 1, chapter_id="chapter.xhtml",
            render_domain_id=f"p:{index}", source_unit_id=f"u{index}",
        )
        for index in range(1, 8)
    )
    coverage = CoverageMap("j0", atoms, [
        TargetSegment("j0", "s1", ("000001",), "Один."),
        TargetSegment("j0", "s23", ("000002", "000003"), "Слитый 2-3."),
        TargetSegment("j0", "s4", ("000004",), "Безопасный четвертый."),
        TargetSegment("j0", "s56", ("000005", "000006"), "Слитый 5-6."),
        TargetSegment("j0", "s7", ("000007",), "Семь."),
    ], [])
    debts = [
        RenderDebt("alignment", "j0", ("000002", "000003"), ("源文本2", "源文本3"), "Слитый 2-3.", "cross_render_domain_many_to_one"),
        RenderDebt("alignment", "j0", ("000005", "000006"), ("源文本5", "源文本6"), "Слитый 5-6.", "cross_render_domain_many_to_one"),
    ]
    jobs = CoverageOperations()._coverage_debt_jobs(coverage, debts, "chapter.xhtml", root_request_id="root-phase")
    assert len(jobs) == 1
    payload = jobs[0]["payload"]
    assert jobs[0]["debt_kind"] == "alignment"
    assert payload["atom_ids"] == ["000002", "000003", "000004", "000005", "000006"]
    assert payload["phase_shift_window"]["strategy"] == "bounded_structural_phase_shift_window"
    assert payload["phase_shift_window"]["added_atom_ids"] == ["000004"]
    assert len(payload["phase_shift_window"]["source_debts"]) == 2


def test_cross_debt_guard_rejects_short_duplicate_from_distinct_sources() -> None:
    # Даже если два repairs пришли одним pack без read-only neighbor context, короткий duplicate не должен commit-нуться дважды.
    first_row = _debt_row()
    first_row.update({"debt_id": "d1", "parent_task_id": "parent-1"})
    first_row["payload"] = {"atom_ids": ["000001"], "source_texts": ["你相信吗？"]}
    second_row = _debt_row()
    second_row.update({"debt_id": "d2", "parent_task_id": "parent-2"})
    second_row["payload"] = {"atom_ids": ["000002"], "source_texts": ["我当然相信！"]}
    first = debt_work_item(first_row, now=2.0)
    second = debt_work_item(second_row, now=2.0)
    pack = RequestPack("p-short-cross", "missing", [first, second], first.source_chars + second.source_chars, first.expected_output_chars + second.expected_output_chars)
    raw = "\n".join([
        json.dumps({"debt_id": "d1", "segments": [{"covers": ["000001"], "translation": "Верю, конечно верю!"}]}, ensure_ascii=False),
        json.dumps({"debt_id": "d2", "segments": [{"covers": ["000002"], "translation": "Верю, конечно верю!"}]}, ensure_ascii=False),
    ])
    accepted, errors = parse_debt_pack_response(raw, pack)
    assert set(accepted) == {"d1"}
    assert errors["d2"].startswith("CROSS_ITEM_CONTAMINATION_SUSPECTED")


def test_structural_phase_shift_window_does_not_bridge_large_gap_or_atom_cap() -> None:
    # Coalescing остается bounded: не переписываем полглавы только потому, что в ней несколько независимых debts.
    atoms = tuple(
        SourceAtom(
            "j0", f"{index:06d}", f"源文本{index}", index - 1, chapter_id="chapter.xhtml",
            render_domain_id=f"p:{index}", source_unit_id=f"u{index}",
        )
        for index in range(1, 18)
    )
    coverage = CoverageMap("j0", atoms, [
        TargetSegment("j0", f"s{index}", (f"{index:06d}",), f"Перевод {index}.")
        for index in range(1, 18)
    ], [])
    debts = [
        RenderDebt("alignment", "j0", ("000002", "000003"), ("源文本2", "源文本3"), "A", "cross_render_domain_many_to_one"),
        RenderDebt("alignment", "j0", ("000007", "000008"), ("源文本7", "源文本8"), "B", "cross_render_domain_many_to_one"),
        RenderDebt("alignment", "j0", tuple(f"{index:06d}" for index in range(9, 15)), tuple(f"源文本{index}" for index in range(9, 15)), "C", "cross_render_domain_many_to_one"),
        RenderDebt("alignment", "j0", ("000015", "000016"), ("源文本15", "源文本16"), "D", "cross_render_domain_many_to_one"),
    ]
    jobs = CoverageOperations()._coverage_debt_jobs(coverage, debts, "chapter.xhtml", root_request_id="root-bounded")
    scopes = [job["payload"]["atom_ids"] for job in jobs]
    assert scopes[0] == ["000002", "000003"]  # gap to next debt is too large
    assert scopes[1] == [f"{index:06d}" for index in range(7, 17)]
    assert jobs[1]["payload"]["phase_shift_window"]["strategy"] == "bounded_structural_phase_shift_window"


def test_structural_phase_shift_window_respects_atom_cap() -> None:
    atoms = tuple(
        SourceAtom(
            "j0", f"{index:06d}", f"源文本{index}", index - 1, chapter_id="chapter.xhtml",
            render_domain_id=f"p:{index}", source_unit_id=f"u{index}",
        )
        for index in range(1, 15)
    )
    coverage = CoverageMap("j0", atoms, [
        TargetSegment("j0", f"s{index}", (f"{index:06d}",), f"Перевод {index}.")
        for index in range(1, 15)
    ], [])
    debts = [
        RenderDebt("alignment", "j0", tuple(f"{index:06d}" for index in range(1, 7)), tuple(f"源文本{index}" for index in range(1, 7)), "A", "cross_render_domain_many_to_one"),
        RenderDebt("alignment", "j0", tuple(f"{index:06d}" for index in range(7, 13)), tuple(f"源文本{index}" for index in range(7, 13)), "B", "cross_render_domain_many_to_one"),
        RenderDebt("alignment", "j0", ("000013", "000014"), ("源文本13", "源文本14"), "C", "cross_render_domain_many_to_one"),
    ]
    jobs = CoverageOperations()._coverage_debt_jobs(coverage, debts, "chapter.xhtml", root_request_id="root-cap")
    scopes = [job["payload"]["atom_ids"] for job in jobs]
    assert scopes[0] == [f"{index:06d}" for index in range(1, 13)]
    assert scopes[1] == ["000013", "000014"]
    assert jobs[0]["payload"]["phase_shift_window"]["strategy"] == "bounded_structural_phase_shift_window"
