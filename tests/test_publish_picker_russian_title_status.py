from source_contracts import read_feature_source
from pathlib import Path

from full_cycle_app.sources.chapter_titles import editor_chapter_title


ROOT = Path(__file__).resolve().parents[1]
DIALOGS = ROOT / "src" / "full_cycle_app" / "projects" / "ui" / "dialogs.py"


def test_publish_picker_has_separate_source_translation_and_editor_status_columns() -> None:
    # Publish picker должен разделять source-title, русский title и статус редактора, не меняя остальные поля.
    source = read_feature_source(DIALOGS)
    assert 'PUBLISH_HEADERS = ["Выбрать", "#", "Глава", "Источник", "Перевод", "Статус", "Выкладка", "Платно", "Отложка"]' in source
    assert "return self._translated_title(entry) if is_publish else self._translation_text(entry)" in source
    assert "return self._editor_status_text(entry)" in source
    assert 'status_column = 5 if is_publish else -1' in source


def test_publish_picker_uses_same_russian_title_helper_as_editor() -> None:
    # Русское название должно извлекаться из heading перевода, а китайский source-title оставаться отдельным полем.
    title = editor_chapter_title(
        33,
        "第33章 暴走的克拉克",
        "<h1>Глава 33. Разъярённый Кларк</h1><p>Текст</p>",
    )
    assert title == "Глава 33. Разъярённый Кларк"
    source = read_feature_source(DIALOGS)
    assert 'return str(entry.get("chapter_title") or "")' in source
    assert "editor_chapter_title(" in source


def test_publish_picker_keeps_paid_and_delayed_columns_after_status_insert() -> None:
    # Добавленная колонка статуса не должна менять смысл существующих чекбоксов публикации.
    source = read_feature_source(DIALOGS)
    assert 'column == 7:\n            return Qt.CheckState.Checked if chapter_index in self._paid' in source
    assert 'column == 8:\n            return Qt.CheckState.Checked if chapter_index in self._delayed' in source
    assert 'self._action == "publish" and index.column() in (7, 8)' in source
    assert 'self._action == "publish" and column == 7:\n            target = self._paid' in source
    assert 'self._action == "publish" and column == 8:\n            target = self._delayed' in source


def test_publish_picker_refreshes_only_editor_title_and_status_fields_from_store() -> None:
    # При открытии publish picker берём свежие editor-данные, не подменяя остальные TOC/publish поля.
    source = read_feature_source(DIALOGS)
    assert "list_source_chapter_summaries(" in source
    assert 'for key in ("translated_html_head", "translation_status", "translation_error", "translated_text_len")' in source
