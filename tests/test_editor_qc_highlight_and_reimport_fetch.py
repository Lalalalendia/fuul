from source_contracts import read_feature_source
from pathlib import Path

from full_cycle_app.quality.ui.highlight import qc_highlight_ranges


ROOT = Path(__file__).resolve().parents[1]
EDITOR = ROOT / "src" / "full_cycle_app" / "translation" / "ui" / "editor" / "window.py"
SYNC = ROOT / "src" / "full_cycle_app" / "rulate" / "chapter_sync.py"
FETCH_FLOW = ROOT / "src" / "full_cycle_app" / "rulate" / "chapter_fetch.py"


def test_qc_highlight_marks_whole_line_for_position_only_language_issue() -> None:
    # Проверяет постоянную строковую подсветку там, где QC хранит только pos, а hit является диагностикой.
    text = "Первая строка.\nMarvel Studios appears here.\nПоследняя строка."
    pos = text.index("Marvel")
    ranges = qc_highlight_ranges(text, text, [{"key": "en", "hit": "Найден английский текст", "pos": pos}])
    assert len(ranges) == 1
    start, end = ranges[0]
    assert text[start:end] == "Marvel Studios appears here."


def test_qc_highlight_uses_real_hit_but_not_synthetic_summary() -> None:
    # Проверяет подсветку найденного мусора и запрет бессмысленной подсветки summary-only QC.
    text = "Нормальный абзац.\nПодпишитесь на автора прямо сейчас\nЕщё текст."
    hit = "Подпишитесь на автора прямо сейчас"
    assert qc_highlight_ranges(text, text, [{"key": "site_garbage", "hit": hit}])
    assert qc_highlight_ranges(text, text, [{"key": "overcompress", "hit": "len=4000, marks=2"}]) == []


def test_editor_keeps_qc_highlight_when_foreign_search_is_cleared() -> None:
    # Защищает два независимых ExtraSelection слоя: постоянный QC и временный поиск латиницы/CJK.
    source = read_feature_source(EDITOR)
    assert "def _apply_qc_highlights" in source
    assert "def _apply_combined_highlights" in source
    clear_body = source.split("def _clear_foreign_highlight", 1)[1].split("def reject", 1)[0]
    assert "self._apply_combined_highlights()" in clear_body
    assert 'fmt.setBackground(QColor("#FFF59D"))' in source


def test_rulate_text_collection_delegates_to_reimport_flow() -> None:
    # Защищает единый browser-flow «Собрать тексты» без дублирования алгоритма.
    sync = read_feature_source(SYNC)
    fetch_flow = read_feature_source(FETCH_FLOW)
    assert "ReimportChapterFetchFlow" in sync
    assert "fetch_flow.collect_current_chapter(page)" in sync
    assert "🔐 Проверяю авторизацию..." in sync
    for token in (
        "div.tools > a.edit[title='Редактировать перевод']",
        "input[name='onEditor']",
        "textarea.cke_source",
        "div.text",
        "div.chic-pages a",
        "await fetch(url)",
        'h.includes("Скачать")',
        'h.includes("tl.rulate.ru/book/")',
    ):
        assert token in fetch_flow
