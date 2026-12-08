from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SHELL = ROOT / "src/full_cycle_app/projects/ui/card/shell.py"
PUBLISHING = ROOT / "src/full_cycle_app/projects/ui/card/publishing.py"


def test_n21_import_ui_keeps_chapter_exchange_controls():
    text = SHELL.read_text(encoding="utf-8")
    assert "EPUB, TXT, DOCX, HTML, FB2 или ZIP с DOCX" in text
    assert 'self.export_source_chapters_button = QPushButton("📄 Экспорт исходников")' in text
    assert 'self.export_translation_chapters_button = QPushButton("📄 Экспорт переводов")' in text
    assert 'self.reimport_chapters_button = QPushButton("📥 Реимпорт")' in text
    assert "self._export_all_source_chapters" in text
    assert "self._export_all_translated_chapters" in text
    assert "self._reimport_chapter_archive" in text


def test_action_state_tolerates_optional_exchange_widgets_during_init():
    text = PUBLISHING.read_text(encoding="utf-8")
    assert 'getattr(self, button_name, None)' in text
    assert '"export_source_chapters_button"' in text
    assert '"export_translation_chapters_button"' in text
    assert '"reimport_chapters_button"' in text
