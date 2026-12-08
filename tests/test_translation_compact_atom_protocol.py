from __future__ import annotations

import json

from full_cycle_app.translation.gemini.core.translation_units import (
    SourceAtom,
    build_semantic_groups,
    serialize_source_atoms_for_prompt,
)
from full_cycle_app.translation.gemini.core.worker_helpers.prompt_builder import PromptBuilder


class _ContextManager:
    def format_glossary_for_prompt(self, **kwargs):
        return ""


def _unit(index: int, text: str | None = None) -> dict:
    return {
        "unit_id": f"{index:06d}",
        "source_text": text or f"第{index}段需要完整翻译的中文正文。",
        "render_domain_id": f"p:{index // 4:06d}",
        "source_unit_id": f"src:{index:06d}",
    }


def _source_payload_from_prompt(prompt: str) -> dict:
    return json.loads(prompt.rsplit("SOURCE_ATOMS_JSON:\n", 1)[1].strip())


def test_single_job_source_atoms_use_columnar_rows_without_repeated_job_id() -> None:
    atoms = [
        SourceAtom("j0", "000000", "第一段", 0, render_domain_id="p:0"),
        SourceAtom("j0", "000001", "第二段", 1, render_domain_id="p:0"),
    ]
    payload = json.loads(serialize_source_atoms_for_prompt(atoms, build_semantic_groups(atoms)))
    assert payload["columns"] == ["atom_id", "semantic_group_id", "render_domain_id", "source_text"]
    assert payload["rows"] == [
        ["000000", "g0000", "p:0", "第一段"],
        ["000001", "g0000", "p:0", "第二段"],
    ]
    assert "job_id" not in payload["columns"]


def test_multi_job_source_atoms_keep_request_local_ownership_in_one_column() -> None:
    atoms = [
        SourceAtom("r000001", "000000", "甲", 0, render_domain_id="p:0"),
        SourceAtom("r000002", "000000", "乙", 0, render_domain_id="p:0"),
    ]
    groups = []
    for job_id in ("r000001", "r000002"):
        groups.extend(build_semantic_groups([atom for atom in atoms if atom.job_id == job_id]))
    payload = json.loads(serialize_source_atoms_for_prompt(atoms, groups, include_job_id=True))
    assert payload["columns"] == ["job_id", "atom_id", "semantic_group_id", "render_domain_id", "source_text"]
    assert payload["rows"][0][:3] == ["r000001", "000000", "r000001:g0000"]
    assert payload["rows"][1][:3] == ["r000002", "000000", "r000002:g0000"]


def test_single_job_translation_pack_omits_job_column_but_keeps_output_identity() -> None:
    builder = PromptBuilder("", _ContextManager(), False)
    prompt, atoms_by_job, report = builder.prepare_translation_pack_for_api([
        {
            "job_id": "r000001",
            "source_html": "<p>第一段</p><p>第二段</p>",
            "source_units": [_unit(0, "第一段"), _unit(1, "第二段")],
            "chapter_path": "chapter.xhtml",
            "source_unit_ids": ["src:0", "src:1"],
        }
    ])
    payload = _source_payload_from_prompt(prompt)
    assert list(atoms_by_job) == ["r000001"]
    assert "job_id" not in payload["columns"]
    assert len(payload["rows"]) == 2
    assert "SINGLE-JOB CONTRACT" in prompt
    assert "semantic_group_id never overrides render_domain_id" in prompt
    assert "Do not move speaker attribution" in prompt
    assert 'allowed job_id values are ["r000001"]' in prompt
    assert "atom_format=columnar-v1" in report
    assert "job_column=no" in report


def test_multi_job_translation_pack_includes_job_column_once_in_schema() -> None:
    builder = PromptBuilder("", _ContextManager(), False)
    prompt, _, report = builder.prepare_translation_pack_for_api([
        {"job_id": "r000001", "source_html": "A", "source_units": [_unit(0, "甲")], "chapter_path": "a.xhtml"},
        {"job_id": "r000002", "source_html": "B", "source_units": [_unit(0, "乙")], "chapter_path": "b.xhtml"},
    ])
    payload = _source_payload_from_prompt(prompt)
    assert payload["columns"][0] == "job_id"
    assert [row[0] for row in payload["rows"]] == ["r000001", "r000002"]
    assert "MULTI-JOB CONTRACT" in prompt
    assert "job_column=yes" in report


def test_columnar_protocol_materially_reduces_atom_envelope_without_dropping_fields() -> None:
    atoms = [
        SourceAtom(
            "r000001",
            f"{index:06d}",
            f"第{index}段。魔法阵正在发生变化，人物继续观察并记录细节。",
            index,
            render_domain_id=f"p:{index // 4:06d}",
        )
        for index in range(100)
    ]
    groups = build_semantic_groups(atoms)
    group_by_atom = {}
    for group in groups:
        for atom_id in group.atom_ids:
            group_by_atom[atom_id] = f"{group.job_id}:{group.group_id}"
    legacy = json.dumps([
        {
            "job_id": atom.job_id,
            "atom_id": atom.atom_id,
            "semantic_group_id": group_by_atom[atom.atom_id],
            "render_domain_id": atom.render_domain_id,
            "source_text": atom.source_text,
        }
        for atom in atoms
    ], ensure_ascii=False, separators=(",", ":"))
    compact = serialize_source_atoms_for_prompt(atoms, groups, include_job_id=True)
    assert len(compact.encode("utf-8")) < len(legacy.encode("utf-8")) * 0.72


def test_semantic_groups_never_cross_render_domain_boundary():
    atoms = [
        SourceAtom('j0', '000000', '甲', 0, render_domain_id='p:000001'),
        SourceAtom('j0', '000001', '乙', 1, render_domain_id='p:000001'),
        SourceAtom('j0', '000002', '丙', 2, render_domain_id='p:000002'),
        SourceAtom('j0', '000003', '丁', 3, render_domain_id='p:000002'),
        SourceAtom('j0', '000004', '戊', 4, render_domain_id=''),
        SourceAtom('j0', '000005', '己', 5, render_domain_id=''),
    ]
    groups = build_semantic_groups(atoms, max_atoms=8, max_chars=1400)
    assert [group.atom_ids for group in groups] == [
        ('000000', '000001'),
        ('000002', '000003'),
        ('000004',),
        ('000005',),
    ]
