from __future__ import annotations

from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
POST_REVIEW_UI = ROOT / "src" / "full_cycle_app" / "quality" / "ui" / "post_review.py"
CARD_SHELL = ROOT / "src" / "full_cycle_app" / "projects" / "ui" / "card" / "shell.py"
QUALITY_STORE = ROOT / "src" / "full_cycle_app" / "translation" / "gemini" / "utils" / "translation_quality_store.py"
CARD_PUBLISHING = ROOT / "src" / "full_cycle_app" / "projects" / "ui" / "card" / "publishing.py"


def test_post_review_tab_exposes_four_review_layers_and_bounded_table_page() -> None:
    source = POST_REVIEW_UI.read_text(encoding="utf-8")
    assert '_PAGE_SIZE = 300' in source
    for label in ("⚡ Быстрая", "🧠 Смысл", "📚 Книга", "✍ Литредактор"):
        assert label in source
    assert 'rows = self._visible_rows[start:start + _PAGE_SIZE]' in source
    assert 'api_context_provider' in source


def test_post_review_is_review_only_and_uses_fingerprint_cache() -> None:
    source = POST_REVIEW_UI.read_text(encoding="utf-8")
    assert 'build_post_review_fingerprint' in source
    assert 'get_post_review_cache' in source
    assert 'put_post_review_cache' in source
    assert 'не переписывают главы автоматически' in source
    assert 'save_chapter_translations(' not in source
    assert 'save_translated_chapter_edit(' not in source


def test_project_card_places_post_review_next_to_consistency() -> None:
    source = CARD_SHELL.read_text(encoding="utf-8")
    consistency_pos = source.index('addTab(self.project_term_consistency, "Единообразие")')
    review_pos = source.index('addTab(self.project_post_review, "Перепроверка")')
    assert review_pos > consistency_pos


def test_quality_store_schema_has_one_current_cache_entry_per_chapter_layer() -> None:
    source = QUALITY_STORE.read_text(encoding="utf-8")
    assert 'CREATE TABLE IF NOT EXISTS post_review_cache' in source
    assert 'PRIMARY KEY (project_source_id, chapter_index, layer)' in source


def test_post_review_drops_stale_visible_results_and_blocks_translation_overlap() -> None:
    source = POST_REVIEW_UI.read_text(encoding="utf-8")
    publishing = CARD_PUBLISHING.read_text(encoding="utf-8")
    assert 'self._data_revision += 1' in source
    assert 'self._results = {key: [] for key in _LAYER_LABELS}' in source
    assert 'self._active_data_revision != self._data_revision' in source
    assert 'def set_external_busy' in source
    assert 'project_post_review.is_running()' in publishing

CARD_GLOSSARY = ROOT / "src" / "full_cycle_app" / "projects" / "ui" / "card" / "glossary.py"
CARD_TRANSLATION = ROOT / "src" / "full_cycle_app" / "projects" / "ui" / "card" / "translation.py"


def test_post_review_blocks_source_mutation_overlap_and_tracks_busy_reasons() -> None:
    source = POST_REVIEW_UI.read_text(encoding="utf-8")
    glossary = CARD_GLOSSARY.read_text(encoding="utf-8")
    translation = CARD_TRANSLATION.read_text(encoding="utf-8")
    assert "self._external_busy_reasons: set[str] = set()" in source
    assert "self._external_busy_reasons.add(key)" in source
    assert "self._external_busy_reasons.discard(key)" in source
    assert 'reason="source_toc"' in glossary
    assert 'reason="source_text"' in glossary
    assert 'reason="translation"' in glossary
    assert translation.count("project_post_review.is_running()") >= 2


def test_alice_post_review_exposes_live_operation_log_and_window_progress() -> None:
    source = POST_REVIEW_UI.read_text(encoding="utf-8")
    assert "self.operation_log = QPlainTextEdit()" in source
    assert "Журнал Alice" in source
    assert "log = pyqtSignal(int, str)" in source
    assert "worker.log.connect(self._on_log)" in source
    assert "окно {window_index}/{len(windows)}" in source
    assert 'self.progress.setFormat(f"{text} — %p%")' in source


def test_alice_post_review_routes_operation_log_to_project_log_tab() -> None:
    root = Path(__file__).resolve().parents[1]
    source = (root / "src" / "full_cycle_app" / "quality" / "ui" / "post_review.py").read_text(encoding="utf-8")
    shell = (root / "src" / "full_cycle_app" / "projects" / "ui" / "card" / "shell.py").read_text(encoding="utf-8")
    assert "project_log_requested = pyqtSignal(str)" in source
    assert "[ALICE][POST-REVIEW]" in source
    assert "project_post_review.project_log_requested.connect(self.append_log)" in shell

