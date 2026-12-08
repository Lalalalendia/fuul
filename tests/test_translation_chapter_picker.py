from source_contracts import read_feature_source
from pathlib import Path

from full_cycle_app.translation.selection import (
    format_chapter_ranges,
    missing_translation_indexes,
    retryable_translation_error_indexes,
    selectable_translation_entries,
)


ROOT = Path(__file__).resolve().parents[1]
CARD = ROOT / "src" / "full_cycle_app" / "projects" / "ui" / "dialogs.py"


def test_translation_picker_keeps_only_saved_nonempty_source_chapters() -> None:
    # Проверяет, что picker не предлагает несобранные, ошибочные и пустые source-главы.
    entries = [
        {"chapter_index": 1, "parse_status": "saved", "text_len": 120, "edited_at": "", "edited_text_len": 0},
        {"chapter_index": 2, "parse_status": "saved", "text_len": 0, "edited_at": "2026-08-19 00:00:00", "edited_text_len": 85},
        {"chapter_index": 3, "parse_status": "saved", "text_len": 0, "edited_at": "", "edited_text_len": 0},
        {"chapter_index": 4, "parse_status": "error", "text_len": 300, "edited_at": "", "edited_text_len": 0},
        {"chapter_index": 5, "parse_status": "", "text_len": 0, "edited_at": "", "edited_text_len": 0},
    ]

    assert [entry["chapter_index"] for entry in selectable_translation_entries(entries)] == [1, 2]


def test_translation_picker_reports_unsaved_and_numeric_toc_gaps() -> None:
    # Проверяет, что summary пропусков включает и несобранные главы, и отсутствующие номера внутри TOC.
    entries = [
        {"chapter_index": 1, "parse_status": "saved", "text_len": 100},
        {"chapter_index": 2, "parse_status": "saved", "text_len": 0},
        {"chapter_index": 4, "parse_status": "saved", "text_len": 100},
        {"chapter_index": 5, "parse_status": "error", "text_len": 0},
        {"chapter_index": 7, "parse_status": "saved", "text_len": 100},
    ]

    assert missing_translation_indexes(entries) == [2, 3, 5, 6]
    assert format_chapter_ranges([2, 3, 5, 6, 9]) == "#2–3, #5–6, #9"


def test_translation_picker_ui_uses_filtered_entries_and_gap_summary() -> None:
    # Фиксирует UI-контракт: несобранные строки больше не передаются в translation dialog.
    source = read_feature_source(CARD)
    assert "available_entries = selectable_translation_entries(self._toc_entries)" in source
    assert "missing_indexes=missing_translation_indexes(self._toc_entries)" in source
    assert "Показаны только уже собранные source-главы" in source
    assert "Несобранные главы видны в списке" not in source
    assert 'QMessageBox.information(self, "Перевод", "Нет собранных source-глав для перевода")' in source


def test_translation_picker_can_preselect_only_retryable_errors() -> None:
    # Кнопка «Перевести только ошибки» должна брать только failed/QC-error главы из уже собранного source.
    entries = [
        {"chapter_index": 1, "parse_status": "saved", "text_len": 120, "translation_status": "failed"},
        {"chapter_index": 2, "parse_status": "saved", "text_len": 140, "translation_status": "translated", "translation_quality_status": "accepted"},
        {"chapter_index": 3, "parse_status": "saved", "text_len": 160, "translation_status": "translated", "translation_quality_status": "rejected"},
        {"chapter_index": 4, "parse_status": "saved", "text_len": 180, "translation_status": "translated", "translation_quality_status": "error"},
        {"chapter_index": 5, "parse_status": "saved", "text_len": 0, "translation_status": "failed"},
        {"chapter_index": 6, "parse_status": "error", "text_len": 200, "translation_status": "failed"},
        {"chapter_index": 7, "parse_status": "saved", "text_len": 170, "translation_status": "translated", "translation_quality_status": "pending"},
    ]

    assert retryable_translation_error_indexes(entries) == [1, 3, 4]


def test_translation_picker_does_not_restore_removed_errors_only_button() -> None:
    # Ошибочные главы по-прежнему вычисляются helper-ом, но отдельная устаревшая кнопка в picker не возвращается.
    source = read_feature_source(CARD)
    assert 'QPushButton("Перевести только ошибки")' not in source
