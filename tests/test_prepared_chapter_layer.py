from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from full_cycle_app.translation.gemini.core.prepared_chapter import (
    clear_prepared_chapter_cache,
    prepare_glossary_context,
    prepare_provider_chunk,
    prepare_source_from_store,
    prepare_target_snapshot,
    prepared_chapter_cache_metrics,
)
from full_cycle_app.translation.gemini.core.worker_helpers.prompt_builder import PromptBuilder
from full_cycle_app.translation.gemini.core.worker_helpers.translation_completeness import build_translation_unit_payload
from full_cycle_app.translation.gemini.utils.language_tools import GlossaryRegexService
from full_cycle_app.translation.gemini.utils.preparation_metrics import preparation_metrics_snapshot, reset_preparation_metrics
from full_cycle_app.translation.gemini.utils.translation_gates import run_translation_gates
from full_cycle_app.translation.gemini.utils.translation_quality_store import TranslationQualityStore


class _GlossaryContext:
    def __init__(self) -> None:
        # Provides the minimum production glossary contract required by the cached translation context compiler.
        self.global_glossary = {
            '世界樹': {
                'rus': 'Древо Мира',
                'note': 'Система; Концепт',
                'authority': 'required',
                'scope': 'project',
            }
        }
        self.version_map = {}
        self.glossary_authority = {'status': 'READY', 'entry_count': 1, 'source': 'test'}
        self.regex_service = GlossaryRegexService(self.global_glossary)
        self._prepared_glossary_revision = 1

    def _apply_versioning(self, glossary, current_chapters_list):
        # Preserves the exact glossary for this test because chapter versioning is not under test here.
        return glossary


def _prompt_builder() -> PromptBuilder:
    # Builds the real placeholder implementation without requiring a full translation worker.
    return PromptBuilder('', object(), False)


def test_source_snapshot_uses_durable_units_without_second_parse(tmp_path) -> None:
    # Proves exact source registration parses once and subsequent preparation reuses SQLite source_units plus RAM cache.
    clear_prepared_chapter_cache()
    reset_preparation_metrics()
    store = TranslationQualityStore(str(tmp_path))
    html = '<html><body><h1>第1章 Test</h1><p>世界樹。</p><p>第二段。</p></body></html>'
    first = prepare_source_from_store(store, 'OEBPS/chapter1.xhtml', html)
    second = prepare_source_from_store(store, 'OEBPS/chapter1.xhtml', html)
    assert first.document_id == second.document_id
    assert [unit['source_unit_id'] for unit in first.translatable_source_units] == [
        unit['source_unit_id'] for unit in second.translatable_source_units
    ]
    metrics = preparation_metrics_snapshot()
    assert metrics['beautifulsoup_parse_source']['count'] == 1
    cache = prepared_chapter_cache_metrics()
    assert cache['source.build'] == 1
    assert cache['source.hit'] >= 1


def test_provider_bundle_matches_legacy_payload_and_is_reused() -> None:
    # Proves one-pass provider preparation preserves exact atoms/render domains and reuses media maps on cache hits.
    clear_prepared_chapter_cache()
    builder = _prompt_builder()
    html = '<body><p>第一段<img src="x.jpg"/>第二段</p><p><a href="https://example.com/long/path">第三段</a></p></body>'
    first = prepare_provider_chunk(html, builder)
    expected = build_translation_unit_payload(first.content_with_placeholders)
    assert [dict(item) for item in first.provider_units] == expected
    assert first.unit_count == len(expected)
    builder.media_map = {}
    builder.link_map = {}
    second = prepare_provider_chunk(html, builder)
    assert second is first
    assert builder.media_map == first.media_map
    assert builder.link_map == first.link_map
    cache = prepared_chapter_cache_metrics()
    assert cache['provider.build'] == 1
    assert cache['provider.hit'] == 1


def test_glossary_context_is_shared_until_revision_changes() -> None:
    # Proves prompt/QA context compilation is cached by source plus monotonic glossary revision and invalidates narrowly.
    clear_prepared_chapter_cache()
    context = _GlossaryContext()
    html = '<body><p>世界樹正在崩塌。</p></body>'
    first = prepare_glossary_context(context, html, ['chapter.xhtml'])
    second = prepare_glossary_context(context, html, ['chapter.xhtml'])
    assert second is first
    assert first.compiled['required'][0]['t'] == 'Древо Мира'
    context._prepared_glossary_revision += 1
    third = prepare_glossary_context(context, html, ['chapter.xhtml'])
    assert third is not first
    cache = prepared_chapter_cache_metrics()
    assert cache['glossary.build'] == 2
    assert cache['glossary.hit'] == 1


def test_target_snapshot_is_shared_between_gate_passes() -> None:
    # Proves deterministic QA can reuse one parsed target snapshot without changing its glossary verdict.
    clear_prepared_chapter_cache()
    context = _GlossaryContext()
    source = '<body><p>世界樹正在崩塌。</p></body>'
    target = '<body><p>Древо Мира рушится.</p></body>'
    first = run_translation_gates(source, target, context_manager=context, current_chapters_list=['chapter.xhtml'])
    second = run_translation_gates(source, target, context_manager=context, current_chapters_list=['chapter.xhtml'])
    assert first == second == []
    snapshot = prepare_target_snapshot(target)
    assert snapshot.visible_text_nodes == ('Древо Мира рушится.',)
    cache = prepared_chapter_cache_metrics()
    assert cache['target.build'] == 1
    assert cache['target.hit'] >= 2
    assert cache['glossary.build'] == 1
    assert cache['glossary.hit'] >= 1


def test_target_cache_single_flight_builds_once_for_concurrent_workers() -> None:
    # Proves concurrent workers share one preparation build instead of parsing the same target independently.
    clear_prepared_chapter_cache()
    html = '<body>' + ''.join(f'<p>Строка {index}</p>' for index in range(200)) + '</body>'
    with ThreadPoolExecutor(max_workers=8) as executor:
        snapshots = list(executor.map(lambda _: prepare_target_snapshot(html), range(16)))
    assert all(snapshot is snapshots[0] for snapshot in snapshots)
    cache = prepared_chapter_cache_metrics()
    assert cache['target.build'] == 1
    assert cache['target.hit'] == 15
