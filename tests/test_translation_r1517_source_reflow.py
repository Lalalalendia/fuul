from __future__ import annotations

import json

from full_cycle_app.translation.gemini.core.worker_helpers.prompt_builder import PromptBuilder
from full_cycle_app.translation.gemini.utils.text import prettify_translation_html


class _ContextManager:
    def format_glossary_for_prompt(self, **kwargs):
        return ""


def _contract_from_prompt(prompt: str) -> dict:
    block = prompt.split("RENDER_DOMAIN_CONTRACT:\n", 1)[1].split("\n\nSOURCE_ATOMS_JSON:\n", 1)[0]
    return json.loads(block)


def test_source_without_terminal_punctuation_overrides_target_inserted_period_before_lowercase_continuation() -> None:
    source = '<html><body><p>随着“矢量控制”的启动</p><p>夏洛周围的空间变成了死亡区域。</p></body></html>'
    target = '<html><body><p>С активацией «Векторного контроля.»</p><p>пространство вокруг Сяло превратилось в зону смерти.</p></body></html>'
    result = prettify_translation_html(target, source_html=source)
    assert 'С активацией «Векторного контроля» пространство вокруг Сяло превратилось в зону смерти.' in result
    assert '«Векторного контроля.»' not in result
    assert '</p>\n\n<p>пространство вокруг' not in result


def test_source_terminal_punctuation_blocks_source_aware_merge() -> None:
    source = '<html><body><p>片刻之后。</p><p>他转身离开。</p></body></html>'
    target = '<html><body><p>Секунду спустя.</p><p>Он развернулся и ушёл.</p></body></html>'
    result = prettify_translation_html(target, source_html=source)
    assert '<p>Секунду спустя.</p>' in result
    assert '<p>Он развернулся и ушёл.</p>' in result


def test_source_aware_reflow_is_fail_closed_when_paragraph_shapes_do_not_match() -> None:
    source = '<html><body><p>无句号续接</p><div><p>下一句。</p></div></body></html>'
    target = '<html><body><p>Начало.</p><p>продолжение.</p></body></html>'
    result = prettify_translation_html(target, source_html=source)
    assert '<p>Начало.</p>' in result
    assert '<p>Продолжение.</p>' in result


def test_runtime_render_domain_contract_groups_exact_source_owned_runs() -> None:
    builder = PromptBuilder("", _ContextManager(), False)
    prompt, _, report = builder.prepare_translation_pack_for_api([
        {
            'job_id': 'r1',
            'source_html': '<p>甲乙</p><p>丙</p>',
            'source_units': [
                {'unit_id': '000000', 'source_text': '甲', 'render_domain_id': 'p:000001'},
                {'unit_id': '000001', 'source_text': '乙', 'render_domain_id': 'p:000001'},
                {'unit_id': '000002', 'source_text': '丙', 'render_domain_id': 'p:000002'},
            ],
            'chapter_path': 'chapter.xhtml',
        }
    ])
    contract = _contract_from_prompt(prompt)
    assert contract == {
        'jobs': [['r1', [
            ['000000', '000001'],
            ['000002'],
        ]]]
    }
    assert 'Emit exactly ONE TARGET_SEGMENT for every contract covers row' in prompt
    assert 'literary paragraph reflow only AFTER provenance' in prompt
    assert 'render_domains=2' in report


def test_empty_render_domain_atoms_remain_independent_contract_rows() -> None:
    builder = PromptBuilder("", _ContextManager(), False)
    rows = builder._render_domain_rows([
        type('A', (), {'atom_id': '000000', 'render_domain_id': ''})(),
        type('A', (), {'atom_id': '000001', 'render_domain_id': ''})(),
    ])
    assert rows == [['', ['000000']], ['', ['000001']]]
