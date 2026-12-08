from pathlib import Path

from full_cycle_app.sources.normalization import (
    apply_hangul_mapping,
    learn_timotxt_hangul_mapping,
    normalize_glossary_rows,
)
from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.translation.epub_bridge import working_source_text


def _make_timotxt_store(tmp_path: Path) -> tuple[ProjectStore, int, int]:
    store = ProjectStore(tmp_path / "projects.sqlite3")
    account_id = store.add_account(login="owner", site_user_id=3301)
    project_id = store.add_project(
        rulate_book_id=33001,
        rulate_url="https://tl.rulate.ru/book/33001",
        title_ru="Timotxt test",
        account_id=account_id,
    )
    source_id = store.add_or_update_source(
        project_id=project_id,
        source_book_id=117,
        source_url="https://www.timotxt.com/2010493463/",
        domain="timotxt.com",
        external_book_id="2010493463",
        toc_count=2,
    )
    return store, project_id, source_id


def test_mapping_is_learned_only_from_exact_parallel_evidence() -> None:
    rows = [
        {"project_id": 1, "original": "空間寶녪", "rus": "Камень Пространства"},
        {"project_id": 2, "original": "空間寶石", "rus": "Камень Пространства"},
        {"project_id": 1, "original": "綠꾫人", "rus": "Халк"},
        {"project_id": 2, "original": "綠巨人", "rus": "Халк"},
    ]
    learned = learn_timotxt_hangul_mapping(rows)
    assert learned["mapping"]["녪"] == "石"
    assert learned["mapping"]["꾫"] == "巨"
    assert learned["conflicts"] == {}


def test_conflicting_codepoint_evidence_fails_closed() -> None:
    rows = [
        {"project_id": 1, "original": "甲놊乙", "rus": "A"},
        {"project_id": 2, "original": "甲不乙", "rus": "A"},
        {"project_id": 3, "original": "丙놊丁", "rus": "B"},
        {"project_id": 4, "original": "丙天丁", "rus": "B"},
    ]
    learned = learn_timotxt_hangul_mapping(rows)
    assert "놊" not in learned["mapping"]
    assert set(learned["conflicts"]["놊"]["targets"]) == {"不", "天"}


def test_apply_mapping_preserves_unresolved_hangul() -> None:
    result = apply_hangul_mapping("空間寶녪與놅", {"녪": "石"})
    assert result["text"] == "空間寶石與놅"
    assert result["raw_hangul"] == 2
    assert result["replacements"] == 1
    assert result["unresolved_hangul"] == 1


def test_glossary_normalization_merges_same_target_and_preserves_conflict() -> None:
    rows = [
        {"original": "空間寶石", "rus": "Камень Пространства", "note": "clean"},
        {"original": "空間寶녪", "rus": "Камень Пространства", "note": "corrupt duplicate"},
        {"original": "綠巨人", "rus": "Халк", "note": "clean"},
        {"original": "綠꾫人", "rus": "Зелёный гигант", "note": "conflict"},
    ]
    normalized, stats = normalize_glossary_rows(rows, {"녪": "石", "꾫": "巨"}, mapping_fingerprint="fp")
    by_key = {row["original"]: row for row in normalized}
    assert list(row["original"] for row in normalized).count("空間寶石") == 1
    assert "空間寶녪" not in by_key
    assert "綠꾫人" in by_key
    assert stats == {"renamed": 0, "merged": 1, "conflicts": 1, "unresolved": 0}


def test_repository_keeps_raw_source_and_uses_derived_normalized_working_text(tmp_path: Path) -> None:
    store, project_id, source_id = _make_timotxt_store(tmp_path)
    try:
        store.replace_project_glossary(
            project_id,
            [
                {"original": "空間寶녪", "rus": "Камень Пространства", "note": ""},
                {"original": "空間寶石", "rus": "Камень Пространства", "note": ""},
            ],
        )
        mapping = learn_timotxt_hangul_mapping(store.list_glossary_normalization_corpus())
        store.save_source_chapters(
            project_source_id=source_id,
            chapters=[{
                "chapter_index": 1,
                "chapter_title": "第一章",
                "chapter_url": "https://www.timotxt.com/2010493463/1.html",
                "source_text": "這是空間寶녪，還有놅。",
                "parse_status": "saved",
                "parse_error": "",
            }],
        )
        result = store.normalize_timotxt_source_chapters(
            project_source_id=source_id,
            mapping=mapping["mapping"],
            mapping_fingerprint=mapping["fingerprint"],
            chapter_indexes=[1],
        )
        chapter = store.get_source_chapter(source_id, 1)
        assert chapter is not None
        assert chapter["source_text"] == "這是空間寶녪，還有놅。"
        assert chapter["normalized_source_text"] == "這是空間寶石，還有놅。"
        assert chapter["normalization_status"] == "partial"
        assert working_source_text(chapter) == "這是空間寶石，還有놅。"
        assert result["replacements"] == 1
        assert result["unresolved_hangul"] == 1
    finally:
        store.close()


def test_manual_source_edit_remains_above_normalized_layer(tmp_path: Path) -> None:
    store, _project_id, source_id = _make_timotxt_store(tmp_path)
    try:
        store.save_source_chapters(
            project_source_id=source_id,
            chapters=[{
                "chapter_index": 1,
                "chapter_title": "第一章",
                "chapter_url": "https://www.timotxt.com/2010493463/1.html",
                "source_text": "空間寶녪",
                "parse_status": "saved",
                "parse_error": "",
            }],
        )
        store.normalize_timotxt_source_chapters(
            project_source_id=source_id,
            mapping={"녪": "石"},
            mapping_fingerprint="fp",
            chapter_indexes=[1],
        )
        store.save_source_chapter_edit(
            project_source_id=source_id,
            chapter_index=1,
            edited_text="人工確認文本",
        )
        # A later mapping update may change the derived layer but must not change the effective manual source.
        store.normalize_timotxt_source_chapters(
            project_source_id=source_id,
            mapping={"녪": "石"},
            mapping_fingerprint="fp2",
            chapter_indexes=[1],
        )
        chapter = store.get_source_chapter(source_id, 1)
        assert chapter is not None
        assert chapter["normalized_source_text"] == "空間寶石"
        assert working_source_text(chapter) == "人工確認文本"
    finally:
        store.close()


def test_parser_source_change_invalidates_old_normalized_layer(tmp_path: Path) -> None:
    store, _project_id, source_id = _make_timotxt_store(tmp_path)
    try:
        base = {
            "chapter_index": 1,
            "chapter_title": "第一章",
            "chapter_url": "https://www.timotxt.com/2010493463/1.html",
            "parse_status": "saved",
            "parse_error": "",
        }
        store.save_source_chapters(project_source_id=source_id, chapters=[{**base, "source_text": "空間寶녪"}])
        store.normalize_timotxt_source_chapters(
            project_source_id=source_id,
            mapping={"녪": "石"},
            mapping_fingerprint="fp",
            chapter_indexes=[1],
        )
        store.save_source_chapters(project_source_id=source_id, chapters=[{**base, "source_text": "新的原文"}])
        chapter = store.get_source_chapter(source_id, 1)
        assert chapter is not None
        assert chapter["source_text"] == "新的原文"
        assert chapter["normalized_source_text"] == ""
        assert chapter["normalization_status"] == ""
    finally:
        store.close()


def test_source_snapshot_round_trip_preserves_normalized_as_derived_layer(tmp_path: Path) -> None:
    store, _project_id, source_id = _make_timotxt_store(tmp_path)
    try:
        result = store.import_source_chapter_snapshots(
            project_source_id=source_id,
            chapters=[{
                "chapter_index": 1,
                "chapter_title": "第一章",
                "chapter_url": "https://www.timotxt.com/2010493463/1.html",
                "source_text": "空間寶녪",
                "normalized_source_text": "空間寶石",
                "normalization_status": "normalized",
                "normalization_meta_json": "{\"mapping_fingerprint\": \"fp\"}",
                "normalized_at": "2026-09-05 06:00:00",
                "edited_source_text": "",
            }],
        )
        chapter = store.get_source_chapter(source_id, 1)
        assert result["imported"] == 1
        assert chapter is not None
        assert chapter["source_text"] == "空間寶녪"
        assert chapter["normalized_source_text"] == "空間寶石"
        assert chapter["edited_source_text"] == ""
        assert working_source_text(chapter) == "空間寶石"
    finally:
        store.close()


def test_applied_mapping_becomes_durable_repository_evidence(tmp_path: Path) -> None:
    store, _project_id, source_id = _make_timotxt_store(tmp_path)
    try:
        store.save_source_chapters(
            project_source_id=source_id,
            chapters=[{
                "chapter_index": 1,
                "chapter_title": "第一章",
                "chapter_url": "https://www.timotxt.com/2010493463/1.html",
                "source_text": "空間寶녪",
                "parse_status": "saved",
                "parse_error": "",
            }],
        )
        store.normalize_timotxt_source_chapters(
            project_source_id=source_id,
            mapping={"녪": "石"},
            mapping_fingerprint="fp",
            chapter_indexes=[1],
        )
        assert store.list_timotxt_normalization_mapping_evidence()["녪"] == "石"
    finally:
        store.close()
