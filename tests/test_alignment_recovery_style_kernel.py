from __future__ import annotations

import json
from pathlib import Path

from full_cycle_app.translation.gemini.core.request_packing import RequestPack, WorkItem, build_debt_pack_prompt
from full_cycle_app.translation.gemini.core.worker_helpers.prompt_builder import PromptBuilder
from full_cycle_app.translation.gemini.utils.run_diagnostics import RunDiagnostics


WORKERS = Path('src/full_cycle_app/translation/gemini/core/workers.py')
DEFAULT_PROMPT = Path('src/full_cycle_app/resources/translation/default_prompt.txt')


def _builder(custom_prompt: str = '') -> PromptBuilder:
    return PromptBuilder(custom_prompt, context_manager=None, use_system_instruction=False)


def _alignment_pack(job_count: int = 9) -> RequestPack:
    items = []
    for index in range(job_count):
        atom_ids = [f'{index * 2:06d}', f'{index * 2 + 1:06d}']
        payload = {
            'atom_ids': atom_ids,
            'source_texts': ['魔法世界中的一段需要重新对齐的原文。', '角色继续说话并做出动作。'],
            'current_translation': 'Это уже готовый литературный перевод, который нужно лишь правильно распределить по атомам. ' * 2,
            'left_source_context': '前文上下文' * 12,
            'left_target_context': 'Левый соседний русский контекст для непрерывности стиля. ' * 3,
            'right_source_context': '后文上下文' * 12,
            'right_target_context': 'Правый соседний русский контекст для непрерывности стиля. ' * 3,
        }
        items.append(
            WorkItem(
                work_id=f'd{index}', kind='alignment', job_id=f'j{index}', chapter_id=f'chapter-{index}.xhtml',
                payload=payload, source_chars=400, expected_output_chars=900, atom_count=2,
            )
        )
    return RequestPack('alignment-pack', 'alignment', items, source_chars=3600, expected_output_chars=8100)


def test_alignment_style_kernel_is_compact_and_keeps_project_critical_rules() -> None:
    style = _builder()._build_alignment_recovery_style_guidance()
    assert len(style) < 1400
    assert 'current_translation' in style
    assert 'minimal edits' in style
    assert 'GLOSSARY_CONTEXT is authoritative' in style
    assert 'U+2500 ─' in style
    assert 'en dash –' in style
    assert '«...»' in style
    assert 'telepathy/chat/AI/system' in style
    assert 'never use em dash —' in style
    assert 'Do not rewrite already-correct text merely to restyle it.' in style


def test_alignment_kernel_is_far_smaller_than_full_custom_style() -> None:
    full_custom = DEFAULT_PROMPT.read_text(encoding='utf-8')
    builder = _builder(full_custom)
    full_style = builder._build_unit_style_guidance()
    compact_style = builder._build_alignment_recovery_style_guidance()
    assert len(full_style) == 5000
    assert len(compact_style) < len(full_style) * 0.25


def test_alignment_prompt_provider_payload_drops_without_changing_jobs_or_glossary() -> None:
    full_custom = DEFAULT_PROMPT.read_text(encoding='utf-8')
    builder = _builder(full_custom)
    pack = _alignment_pack()
    glossary = 'REQUIRED_BINDINGS=' + json.dumps([
        {'s': '魔法', 't': 'магия', 'i': 'термин мира'},
        {'s': '角色', 't': 'персонаж', 'i': 'контекст'},
    ], ensure_ascii=False, separators=(',', ':'))
    old_prompt = build_debt_pack_prompt(pack, glossary_context=glossary, style_guidance=builder._build_unit_style_guidance())
    new_prompt = build_debt_pack_prompt(pack, glossary_context=glossary, style_guidance=builder._build_alignment_recovery_style_guidance())
    old_profile = RunDiagnostics._profile_alignment_prompt(old_prompt)
    new_profile = RunDiagnostics._profile_alignment_prompt(new_prompt)
    assert old_profile['jobs']['provider_json_string_bytes'] == new_profile['jobs']['provider_json_string_bytes']
    assert old_profile['sections']['glossary_context']['provider_json_string_bytes'] == new_profile['sections']['glossary_context']['provider_json_string_bytes']
    assert new_profile['sections']['style_guidance']['provider_json_string_bytes'] < old_profile['sections']['style_guidance']['provider_json_string_bytes'] * 0.30
    assert new_profile['prompt']['provider_json_string_bytes'] < old_profile['prompt']['provider_json_string_bytes'] * 0.70


def test_worker_selects_compact_style_only_for_alignment() -> None:
    text = WORKERS.read_text(encoding='utf-8')
    block = text.split("chapters = list(dict.fromkeys", 1)[1].split('prompt = build_debt_pack_prompt', 1)[0]
    assert "if pack.kind == 'alignment'" in block
    assert '_build_alignment_recovery_style_guidance' in block
    assert 'else:' in block
    assert '_build_unit_style_guidance' in block
