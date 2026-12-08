from source_contracts import read_feature_source
from pathlib import Path

from full_cycle_app.sources.chapter_titles import (
    editor_chapter_title,
    extract_chapter_number_smart,
    extract_translated_title_from_html,
    normalize_translated_chapter_title,
    remove_duplicate_leading_translated_title_html,
)
from full_cycle_app.quality import QcService
from full_cycle_app.publishing.content import prepare_chapter_for_publish

ROOT = Path(__file__).resolve().parents[1]


def test_old_parser_style_russian_ordinals_are_normalized() -> None:
    # Портирует старое распознавание словесных номеров в общий title-layer.
    assert extract_chapter_number_smart("Глава первая. Росомаха") == 1
    assert extract_chapter_number_smart("Глава четырнадцатая. Первая встреча") == 14
    assert extract_chapter_number_smart("Глава двадцать первая. Тест") == 21
    assert normalize_translated_chapter_title("Глава четырнадцатая. Первая встреча") == "Глава 14. Первая встреча"


def test_editor_uses_russian_first_paragraph_title_instead_of_source_chinese() -> None:
    # Берёт русское название даже когда Gemini оформила заголовок первым p, а source title служебный/китайский.
    html = "<p>Глава 1. Лечение.</p><p>Основной текст.</p>"
    assert extract_translated_title_from_html(html) == "Глава 1. Лечение."
    assert editor_chapter_title(1, "立即阅读", html) == "Глава 1. Лечение."


def test_source_number_safely_repairs_wrong_translated_number_for_display_and_publish() -> None:
    # Если source явно говорит 第15章, ошибочное «Глава первая» исправляется до 15 без догадки по одной позиции списка.
    html = "<p>Глава первая. Росомаха</p><p><b>Текст главы.</b></p>"
    assert editor_chapter_title(15, "第15章 Росомаха", html) == "Глава 15. Росомаха"
    prepared = prepare_chapter_for_publish({
        "chapter_index": 15,
        "chapter_title": "第15章 Росомаха",
        "translated_html": html,
        "translated_text": "Глава первая. Росомаха\nТекст главы.",
    })
    assert prepared["title"] == "Глава 15. Росомаха"
    assert "Глава первая" not in prepared["html"]
    assert "<b>Текст главы.</b>" in prepared["html"]


def test_qc_detects_word_number_mismatch_against_actual_chapter() -> None:
    # QC ловит ту же ошибку до публикации даже если номер написан словом.
    qc = QcService().run_chapter_checks({
        "id": 15,
        "chapter_no": 15,
        "title": "Глава первая. Росомаха",
        "body": "Достаточно длинный русский текст главы. " * 20,
    })
    assert "title_num_mismatch" in qc["flags"]
    assert any(item.get("key") == "title_num_mismatch" for item in qc["issues"])


def test_duplicate_heading_paragraph_is_removed_automatically() -> None:
    html = (
        "<body>"
        "<h1>Глава 49. 49 Тебе конец, я же говорю: Мерфи – человек крайне злопамятный</h1>"
        "<p>Глава 49. 49. Тебе конец, я же говорю: Мерфи — человек крайне злопамятный.</p>"
        "<p>Шумная спасательная операция продолжалась.</p>"
        "</body>"
    )
    cleaned_html, cleaned_text, changed = remove_duplicate_leading_translated_title_html(html)
    assert changed is True
    assert cleaned_text.count("Глава 49") == 1
    assert "Шумная спасательная операция продолжалась." in cleaned_text
    assert cleaned_html.count("<p>") == 1


def test_nonduplicate_first_paragraph_is_not_removed() -> None:
    html = "<h1>Глава 49. Конец</h1><p>Глава 49. Конец оказался только началом истории.</p>"
    cleaned_html, cleaned_text, changed = remove_duplicate_leading_translated_title_html(html)
    assert changed is False
    assert cleaned_html == html
    assert "только началом" in cleaned_text


def test_editor_source_contract_uses_russian_titles_and_row_wide_qc_highlight() -> None:
    # Защищает Qt wiring без зависимости тестов от установленного PyQt6 runtime.
    source = read_feature_source((ROOT / "src/full_cycle_app/translation/ui/editor/window.py"))
    assert "return self._display_title(chapter)" in source
    assert 'if severity in {"warn", "error"} or issues or self._title_number_mismatch(chapter):' in source
    assert 'color = self.QC_COLORS["warn"]' in source
    assert "self.title_edit.setText(display_title)" in source
    assert 'return "⚠ №" if self._title_number_mismatch(chapter)' in source
