from source_contracts import read_feature_source
from pathlib import Path

from full_cycle_app.translation.text_replace import TextReplaceOptions, count_text_matches, replace_visible_html_text


EDITOR = Path("src/full_cycle_app/translation/ui/editor/window.py")
PROJECTS = Path("src/full_cycle_app/storage/store.py")


def test_visible_html_replace_preserves_markup_and_skips_attributes() -> None:
    # Проверяет безопасную замену только видимого текста без изменения URL/атрибутов HTML.
    html = '<p data-name="Альтрон">Альтрон и <b>Альтрон</b></p><a href="/Альтрон">ссылка</a>'
    options = TextReplaceOptions(search="Альтрон", replacement="Вижен")
    rendered, plain, count = replace_visible_html_text(html, options)
    assert count == 2
    assert 'data-name="Альтрон"' in rendered
    assert 'href="/Альтрон"' in rendered
    assert "Вижен и" in rendered
    assert "Вижен" in plain


def test_replace_supports_case_whole_word_and_regex() -> None:
    # Защищает literal/whole-word и regex режимы массовой замены.
    literal = TextReplaceOptions(search="Тор", replacement="Локи", whole_word=True)
    rendered, plain, count = replace_visible_html_text("<p>Тор, тор. Торакс.</p>", literal)
    assert count == 2
    assert plain == "Локи, Локи. Торакс."
    regex = TextReplaceOptions(search=r"Глава\s+(\d+)", replacement=r"Эпизод \1", regex=True)
    rendered, plain, count = replace_visible_html_text("<h2>Глава 42</h2>", regex)
    assert count == 1
    assert plain == "Эпизод 42"
    assert count_text_matches("Глава 1\nГлава 2", regex) == 2


def test_editor_exposes_local_delete_scroll_advance_and_bulk_replace() -> None:
    # Фиксирует UI-контракт трёх новых возможностей редактора перевода.
    text = read_feature_source(EDITOR)
    assert 'QPushButton("🗑 Удалить главу")' in text
    assert "clear_chapter_translation" in text
    assert "eventFilter" in text
    assert "verticalScrollBar" in text
    assert 'QPushButton("🔁 Поиск/замена")' in text
    assert '"Текущая глава"' in text
    assert '"Вся книга"' in text
    assert "bulk_replace_chapter_translations" in text


def test_project_store_has_translation_delete_and_bulk_replace_paths() -> None:
    # Проверяет, что локальное удаление не DELETE-ит source row, а mass replace сбрасывает stale QC/provenance.
    text = read_feature_source(PROJECTS)
    clear = text.split("def clear_chapter_translation", 1)[1].split("def ", 1)[0]
    assert "UPDATE source_chapters" in clear
    assert "translated_html = ''" in clear
    assert "DELETE FROM source_chapters" not in clear
    bulk = text.split("def bulk_replace_chapter_translations", 1)[1].split("def ", 1)[0]
    assert "translation_status = 'edited'" in bulk
    assert "translation_qc_json = '{}'" in bulk
    assert "translation_revision_id = 0" in bulk
