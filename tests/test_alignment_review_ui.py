from source_contracts import read_feature_source
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ALIGNMENT_UI = ROOT / "src" / "full_cycle_app" / "quality" / "ui" / "alignment_review.py"
EDITOR = ROOT / "src" / "full_cycle_app" / "translation" / "ui" / "editor" / "window.py"
MAIN_WINDOW = ROOT / "src" / "full_cycle_app" / "ui" / "main_window" / "window.py"


def test_alignment_ui_uses_existing_review_snapshot_and_overlay_only():
    # Проверяет, что visual review читает foundation graph и пишет только review overlay, не provenance authority.
    source = read_feature_source(ALIGNMENT_UI)
    assert "build_alignment_review_snapshot" in source
    assert "set_alignment_review_edge" in source
    assert "record_translation_provenance" not in source
    assert "translation_alignment_edges" not in source


def test_alignment_ui_draws_many_to_many_effective_edges_and_clickable_lines():
    # Проверяет UI-контракт: источник линий только effective_edges, а line-click выбирает оба конца связи.
    source = read_feature_source(ALIGNMENT_UI)
    assert 'self._snapshot.get("effective_edges", [])' in source
    assert "class _AlignmentEdgeItem" in source
    assert "self._on_clicked(self.source_unit_id, self.target_fragment_id)" in source
    assert "QPainterPath" in source and "cubicTo" in source


def test_translated_editor_loads_alignment_by_persisted_translation_revision():
    # Проверяет, что chapter UI использует сохранённый donor revision id и fail-closed для manual edit без provenance.
    source = read_feature_source(EDITOR)
    assert 'self.editor_tabs.addTab(self.alignment_review, "Сопоставление")' in source
    assert 'self.alignment_review.load_revision(int(chapter.get("translation_revision_id") or 0))' in source
    assert "Alignment недоступен: перевод был отредактирован вручную" in read_feature_source(ALIGNMENT_UI)


def test_alignment_editor_receives_project_identity_for_correct_quality_database():
    # Проверяет, что редактор открывает quality DB именно текущего project, а не общий или соседний store.
    editor_source = read_feature_source(EDITOR)
    main_source = read_feature_source(MAIN_WINDOW)
    assert 'f"project_{self._project_id}"' in editor_source
    assert "project_id=project_id" in main_source


def test_alignment_review_actions_support_add_remove_and_machine_reset():
    # Проверяет наличие явных действий link/unlink/reset без скрытой мутации machine graph.
    source = read_feature_source(ALIGNMENT_UI)
    assert 'QPushButton("Связать")' in source
    assert 'QPushButton("Убрать связь")' in source
    assert 'QPushButton("Сбросить к machine")' in source
    assert "machine_connected" in source
