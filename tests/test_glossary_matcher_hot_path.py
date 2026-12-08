from __future__ import annotations

from types import SimpleNamespace

from full_cycle_app.translation.gemini.utils.glossary_tools import ContextManager
from full_cycle_app.translation.gemini.utils.language_tools import GlossaryRegexService
from full_cycle_app.translation.gemini.utils.translation_context import compile_translation_context


def _context(glossary: dict, *, regex_service=None, apply_versioning=None):
    # Строит минимальный context manager для exact translation-context tests.
    context = SimpleNamespace(
        global_glossary=glossary,
        glossary_authority={'status': 'READY'},
        regex_service=regex_service,
    )
    if apply_versioning is not None:
        context._apply_versioning = apply_versioning
    return context


def _required_sources(compiled: dict) -> set[str]:
    # Возвращает source keys из REQUIRED bindings без зависимости от порядка JSON.
    return {entry['s'] for entry in compiled['required']}


def test_exact_matcher_handles_alpha_cjk_nfkc_and_punctuation_boundaries():
    # Проверяет strict exact semantics без повторного per-term regex compile.
    glossary = {
        'Batman': {'rus': 'Бэтмен'},
        'Mr. Wayne!': {'rus': 'мистер Уэйн!'},
        '系统': {'rus': 'система'},
        '白-手': {'rus': 'бай-шоу'},
        'ＡＢＣ': {'rus': 'ABC'},
    }
    service = GlossaryRegexService(glossary)
    nodes = ['BATMAN met Mr. Wayne!', '系统正常', '白-手', 'ABC']
    assert service.find_exact_matches_in_nodes(nodes) == set(glossary)
    assert '白-手' not in service.find_exact_matches_in_nodes(['白手'])
    assert 'Batman' not in service.find_exact_matches_in_nodes(['SuperBatman'])


def test_translation_context_ignores_hidden_nodes_and_returns_only_exact_visible_terms():
    # Проверяет, что script/style не становятся glossary evidence и clean-wall CJK не дает false positive.
    glossary = {
        'Batman': {'rus': 'Бэтмен'},
        '系统': {'rus': 'система'},
        '白-手': {'rus': 'бай-шоу'},
        'HiddenTerm': {'rus': 'скрыто'},
    }
    context = _context(glossary, regex_service=GlossaryRegexService(glossary))
    html = '<html><style>Batman</style><script>HiddenTerm</script><body><p>Batman 系统</p><p>白手</p></body></html>'
    compiled = compile_translation_context(context, html)
    assert _required_sources(compiled) == {'Batman', '系统'}


def test_translation_context_rebuilds_only_for_legacy_matcher_missing_version_only_key():
    # Проверяет compatibility fallback для chapter-version term, отсутствующего в старом cached matcher.
    base = {'Batman': {'rus': 'Бэтмен'}}
    versioned = {**base, '新区': {'rus': 'новый район'}}
    context = _context(
        base,
        regex_service=GlossaryRegexService(base),
        apply_versioning=lambda _base, _chapters: versioned,
    )
    compiled = compile_translation_context(context, '<p>新区 Batman</p>', ['chapter.xhtml'])
    assert _required_sources(compiled) == {'Batman', '新区'}


def test_context_manager_caches_matcher_by_source_key_revision(tmp_path):
    # Проверяет, что изменение target text не перекомпилирует source-key matcher, а новый key перекомпилирует.
    class ProjectManager:
        def load_version_map(self):
            # Возвращает пустую chapter-version map для cache test.
            return {}
    context = ContextManager(tmp_path, use_jieba=False, segment_text=False)
    settings = {
        'full_glossary_data': {'Batman': {'rus': 'Бэтмен'}},
        'glossary_authority': {'status': 'READY'},
        'project_manager': ProjectManager(),
        'fuzzy_threshold': 100,
    }
    context.update_settings(settings)
    first_service = context.regex_service
    context.update_settings({**settings, 'full_glossary_data': {'Batman': {'rus': 'Тёмный рыцарь'}}})
    assert context.regex_service is first_service
    context.update_settings({**settings, 'full_glossary_data': {'Batman': {'rus': 'Бэтмен'}, 'Joker': {'rus': 'Джокер'}}})
    assert context.regex_service is not first_service
    assert context.regex_service.source_keys == frozenset({'Batman', 'Joker'})


def test_translation_context_hot_path_uses_compiled_exact_matcher_directly():
    # Защищает hot path от возврата special-key full scan и per-candidate exact rescans.
    import inspect
    import full_cycle_app.translation.gemini.utils.translation_context as module
    source = inspect.getsource(module.compile_translation_context)
    assert 'find_exact_matches_in_nodes' in source
    assert 'special_keys' not in source
    assert '_contains_exact_term' not in source
    assert 'find_matches(' not in source
