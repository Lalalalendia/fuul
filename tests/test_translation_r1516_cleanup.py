from __future__ import annotations

import json

from full_cycle_app.translation.gemini.core.request_packing import RequestPack, debt_work_item, parse_debt_pack_response
from full_cycle_app.translation.gemini.core.translation_units import target_contamination_suspected
from full_cycle_app.translation.gemini.core.worker_helpers.translation_completeness import strip_source_boilerplate
from full_cycle_app.translation.gemini.utils.source_units import classify_source_text_nodes
from full_cycle_app.translation.gemini.utils.text import prettify_translation_html


def _repair_row(*, debt_id: str = "d1", atom_ids=None, source_texts=None, right_source: str = "", right_target: str = "") -> dict:
    atom_ids = list(atom_ids or ["000084"])
    source_texts = list(source_texts or ["就在電梯即將下墜的剎那。"])
    return {
        "debt_id": debt_id,
        "parent_task_id": f"parent-{debt_id}",
        "debt_kind": "alignment",
        "job_id": "j0",
        "chapter_path": "chapter_000005.xhtml",
        "payload": {
            "atom_ids": atom_ids,
            "source_texts": source_texts,
            "render_domain_ids": [f"p:{index}" for index, _ in enumerate(atom_ids)],
            "right_source_context": right_source,
            "right_target_context": right_target,
        },
        "source_chars": sum(map(len, source_texts)),
        "created_at": 1.0,
    }


def test_diagnostics4_ch5_ten_token_boundary_prefix_is_detected() -> None:
    candidate = "В то мгновение, когда лифт должен был сорваться в бездну."
    neighbor = "В то мгновение, когда лифт должен был сорваться в бездну, активировался «Векторный контроль»."
    assert target_contamination_suspected(
        candidate,
        neighbor,
        "就在電梯即將下墜的剎那。",
        "夏洛的“矢量操作”啟動。",
        short_spillover=True,
    ) is True


def test_diagnostics4_ch5_repair_is_rejected_before_commit() -> None:
    row = _repair_row(
        right_source="夏洛的“矢量操作”啟動。",
        right_target="В то мгновение, когда лифт должен был сорваться в бездну, активировался «Векторный контроль».",
    )
    work = debt_work_item(row, now=2.0)
    pack = RequestPack("p-ch5", "alignment", [work], work.source_chars, work.expected_output_chars)
    raw = json.dumps({
        "debt_id": "d1",
        "segments": [{"covers": ["000084"], "translation": "В то мгновение, когда лифт должен был сорваться в бездну."}],
    }, ensure_ascii=False)
    accepted, errors = parse_debt_pack_response(raw, pack)
    assert accepted == {}
    assert errors["d1"].startswith("CONTEXT_ECHO")


def test_repair_echo_uses_exact_segment_source_not_entire_window() -> None:
    # Первый atom законно повторяет source соседа, второй atom — другой. Whole-window source раньше скрывал эту гарантию.
    repeated_source = "我信，当然信！"
    row = _repair_row(
        atom_ids=["000127", "000128"],
        source_texts=[repeated_source, "然后他转身离开。"],
        right_source=repeated_source,
        right_target="Верю, конечно верю!",
    )
    work = debt_work_item(row, now=2.0)
    pack = RequestPack("p-source-scope", "alignment", [work], work.source_chars, work.expected_output_chars)
    raw = json.dumps({
        "debt_id": "d1",
        "segments": [
            {"covers": ["000127"], "translation": "Верю, конечно верю!"},
            {"covers": ["000128"], "translation": "Затем он развернулся и ушёл."},
        ],
    }, ensure_ascii=False)
    accepted, errors = parse_debt_pack_response(raw, pack)
    assert set(accepted) == {"d1"}
    assert errors == {}


def test_translation_marker_comments_do_not_block_lowercase_paragraph_reflow() -> None:
    marked = (
        '<p><!-- TSEG_000014 --><!-- TSRC_aaaaaaaaaaaa -->Одежда на нем</p>'
        '<p><!-- TSEG_000015 --><!-- TSRC_bbbbbbbbbbbb -->тоже была точь-в-точь как тюремная роба.</p>'
    )
    result = prettify_translation_html(marked)
    assert "TSEG_" not in result and "TSRC_" not in result
    assert "Одежда на нем тоже была точь-в-точь как тюремная роба." in result
    assert "Одежда на нем." not in result


def test_translation_marker_comments_do_not_block_second_real_boundary() -> None:
    marked = (
        '<p><!-- TSEG_000020 --><!-- TSRC_cccccccccccc -->В таких условиях</p>'
        '<p><!-- TSEG_000021 --><!-- TSRC_dddddddddddd -->он очень быстро адаптировался к «Векторному контролю».</p>'
    )
    result = prettify_translation_html(marked)
    assert "В таких условиях он очень быстро адаптировался" in result


def test_tail_warm_hint_is_removed_but_mid_chapter_phrase_is_preserved() -> None:
    tail_html = '<html><body><p>正文第一段。</p><p>溫馨提示:</p></body></html>'
    cleaned = strip_source_boilerplate(tail_html, current_chapter_path="chapter_000005.xhtml")
    assert "正文第一段" in cleaned
    assert "溫馨提示" not in cleaned
    decisions = classify_source_text_nodes(tail_html, current_chapter_path="chapter_000005.xhtml")
    assert decisions[-1]["unit_kind"] == "SOURCE_BOILERPLATE"
    assert decisions[-1]["classification_reason"] == "tail_site_hint_label"

    middle_html = '<html><body><p>溫馨提示:</p><p>这是剧情正文，不是站点尾注。</p></body></html>'
    middle_cleaned = strip_source_boilerplate(middle_html, current_chapter_path="chapter_000005.xhtml")
    assert "溫馨提示" in middle_cleaned
