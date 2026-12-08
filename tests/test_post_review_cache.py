from __future__ import annotations

from full_cycle_app.translation.gemini.utils.translation_quality_store import TranslationQualityStore


def test_post_review_cache_is_exact_fingerprint_and_model_scoped(tmp_path) -> None:
    store = TranslationQualityStore(str(tmp_path / "quality"))
    try:
        store.put_post_review_cache(
            project_source_id=11,
            chapter_index=7,
            layer="semantic",
            fingerprint="fp-a",
            model_id="model-a",
            result={"findings": [{"code": "X"}]},
        )
        hit = store.get_post_review_cache(
            project_source_id=11,
            chapter_index=7,
            layer="semantic",
            fingerprint="fp-a",
            model_id="model-a",
        )
        assert hit is not None
        assert hit["findings"] == [{"code": "X"}]
        assert hit["_cache"]["hit"] is True
        assert store.get_post_review_cache(
            project_source_id=11, chapter_index=7, layer="semantic", fingerprint="fp-b", model_id="model-a"
        ) is None
        assert store.get_post_review_cache(
            project_source_id=11, chapter_index=7, layer="semantic", fingerprint="fp-a", model_id="model-b"
        ) is None
    finally:
        store.close()


def test_post_review_cache_replaces_stale_entry_without_unbounded_history(tmp_path) -> None:
    store = TranslationQualityStore(str(tmp_path / "quality"))
    try:
        store.put_post_review_cache(
            project_source_id=3, chapter_index=9, layer="book", fingerprint="old", model_id="m", result={"claims": [1]}
        )
        store.put_post_review_cache(
            project_source_id=3, chapter_index=9, layer="book", fingerprint="new", model_id="m", result={"claims": [2]}
        )
        rows = store.list_post_review_cache(layer="book")
        assert len(rows) == 1
        assert rows[0]["fingerprint"] == "new"
        assert rows[0]["result"] == {"claims": [2]}
        assert store.get_post_review_cache(
            project_source_id=3, chapter_index=9, layer="book", fingerprint="old", model_id="m"
        ) is None
        assert store.clear_post_review_cache(project_source_id=3, layer="book") == 1
        assert store.list_post_review_cache(layer="book") == []
    finally:
        store.close()
