from __future__ import annotations

from source_contracts import read_feature_source
import html
import re
import time
from pathlib import Path

from full_cycle_app.translation.usage import (
    _estimate_requests_from_unit_groups,
    _provider_unit_groups,
    estimate_translation_usage,
)
from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.translation.gemini.core.worker_helpers.translation_completeness import estimate_translation_request_count
from full_cycle_app.translation.gemini.utils.source_units import MAX_PROVIDER_TRANSLATION_UNITS, MAX_SOURCE_UNIT_CHARS


MAIN_WINDOW = Path("src/full_cycle_app/ui/main_window/window.py")


def _estimate_html(text: str) -> str:
    # Воспроизводит прежний estimate-only HTML, чтобы сравнить fast path с runtime DOM estimator.
    parts = [part.strip() for part in re.split(r"\n\s*\n|\r?\n", str(text or "")) if part.strip()]
    return "<body>" + "".join(f"<p>{html.escape(part)}</p>" for part in parts) + "</body>"


def test_fast_request_estimator_matches_runtime_balanced_split_for_boundary_cases() -> None:
    # Проверяет 80/81 units и сложный paragraph boundary, где простой ceil недооценивает число запросов.
    cases = [
        "\n".join("段落" for _ in range(MAX_PROVIDER_TRANSLATION_UNITS)),
        "\n".join("段落" for _ in range(MAX_PROVIDER_TRANSLATION_UNITS + 1)),
        "x\n" + ("中" * (MAX_SOURCE_UNIT_CHARS * 120)) + "\ny",
    ]
    for text in cases:
        expected = estimate_translation_request_count(_estimate_html(text))
        actual = _estimate_requests_from_unit_groups(_provider_unit_groups(text))
        assert actual == expected
    assert _estimate_requests_from_unit_groups([1, 120, 1]) == 4


def test_usage_estimate_for_100_large_chapters_stays_on_linear_plain_text_path() -> None:
    # Защищает launch hot path от возврата рекурсивного BeautifulSoup estimator для сотен выбранных глав.
    chapter_text = "\n".join("这是一个测试段落。" * 10 for _ in range(300))

    class Store:
        def __init__(self) -> None:
            self.calls: list[tuple[int, int]] = []

        def list_source_chapter_texts_by_indexes(self, source_id, indexes):
            # Возвращает только source payload, который реально нужен usage estimator.
            self.calls.append((int(source_id), len(indexes)))
            return [
                {"chapter_index": index, "source_text": chapter_text, "edited_source_text": "", "edited_at": ""}
                for index in indexes
            ]

        def list_source_chapter_text_samples(self, source_id, *, limit=80):
            # Запрещает fallback scan: все 100 выбранных глав в этом тесте уже известны.
            raise AssertionError(f"unexpected fallback source scan: {source_id=} {limit=}")

    store = Store()
    started = time.perf_counter()
    estimate = estimate_translation_usage(store, 17, list(range(1, 101)), project_id=9)
    elapsed = time.perf_counter() - started

    assert estimate["chapter_count"] == 100
    assert estimate["known_chapters"] == 100
    assert estimate["base_requests"] >= 100
    assert store.calls == [(17, 100)]
    assert elapsed < 3.0, f"100-chapter launch estimate took {elapsed:.3f}s"


def test_launch_store_queries_exclude_unneeded_heavy_payloads(tmp_path: Path) -> None:
    # Проверяет отдельные source/metadata queries, которыми GUI заменяет прежние SELECT * на launch path.
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        account_id = store.add_account(login="launch", site_user_id=501)
        project_id = store.add_project(
            account_id=account_id,
            rulate_book_id=502,
            rulate_url="https://tl.rulate.ru/book/502",
            title_ru="Launch",
        )
        source_id = store.add_or_update_source(
            project_id=project_id,
            source_book_id=503,
            source_url="https://example.test/book/503",
            domain="example.test",
            external_book_id="503",
            toc_count=2,
        )
        store.save_source_chapters(
            project_source_id=source_id,
            chapters=[
                {"chapter_index": 1, "chapter_title": "1", "chapter_url": "https://example.test/1", "source_text": "甲" * 5000},
                {"chapter_index": 2, "chapter_title": "2", "chapter_url": "https://example.test/2", "source_text": "乙" * 5000},
            ],
        )
        source_rows = store.list_source_chapter_texts_by_indexes(source_id, [1, 2])
        metadata_rows = store.list_source_chapter_metadata_for_indexes(source_id, [1, 2])
        assert set(source_rows[0]) == {"chapter_index", "source_text", "edited_source_text", "edited_at"}
        assert "source_text" not in metadata_rows[0]
        assert "edited_source_text" not in metadata_rows[0]
        assert "translated_text" not in metadata_rows[0]
        assert "translated_html" not in metadata_rows[0]
        assert "translation_qc_json" not in metadata_rows[0]
        assert "translation_edited_at" in metadata_rows[0]
    finally:
        store.close()


def test_manual_launch_preflight_and_rebuild_are_wired_to_metadata_only_queries() -> None:
    # Фиксирует UI contract: синхронные launch checks используют metadata selector, а не full chapter SELECT *.
    source = read_feature_source(MAIN_WINDOW)
    rebuild = source.split("def _resolve_translation_rebuild_selection", 1)[1].split("def _manual_translation_preflight", 1)[0]
    preflight = source.split("def _manual_translation_preflight", 1)[1].split("def _format_auto_ranges", 1)[0]
    assert "list_source_chapter_metadata_for_indexes" in rebuild
    assert "list_source_chapters_by_indexes" not in rebuild
    assert "translated_text_len" in rebuild
    assert "list_source_chapter_metadata_for_indexes" in preflight
    assert "list_source_chapters_by_indexes" not in preflight


def test_gemini_start_does_not_force_full_project_card_reload() -> None:
    # Запрещает синхронный full TOC/card refresh сразу после передачи подготовки перевода в worker thread.
    source = read_feature_source(MAIN_WINDOW)
    method = source.split("def _start_gemini_project_session", 1)[1].split("def _resolve_translation_rebuild_selection", 1)[0]
    post_start = method.split("controller.start(", 1)[1].split("except (OSError, ValueError, RuntimeError)", 1)[0]
    assert "self._refresh_project_row(project_id)" in post_start
    assert "self._refresh_project_card(project_id)" not in post_start
