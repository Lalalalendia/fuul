from source_contracts import read_feature_source
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ALIGNMENT_UI = ROOT / 'src' / 'full_cycle_app' / 'quality' / 'ui' / 'alignment_review.py'
EDITOR = ROOT / 'src' / 'full_cycle_app' / 'translation' / 'ui' / 'editor' / 'window.py'


def test_alignment_term_qc_ui_uses_project_glossary_and_quality_store_service():
    # Проверяет, что UI не считает term-QC самостоятельно и получает актуальный project glossary через provider.
    ui_source = read_feature_source(ALIGNMENT_UI)
    editor_source = read_feature_source(EDITOR)
    assert 'build_alignment_term_qc' in ui_source
    assert 'list_project_glossary(self._project_id)' in editor_source
    assert 'glossary_provider=' in editor_source


def test_alignment_term_qc_ui_exposes_learning_actions_without_mutating_glossary():
    # Проверяет явные accept/reject memory actions и отсутствие записи в project glossary из alignment widget.
    source = read_feature_source(ALIGNMENT_UI)
    assert 'QPushButton("✓ Здесь всё правильно")' in source
    assert 'QPushButton("✗ Не считать формой")' in source
    assert 'set_project_term_form_decision' in source
    assert 'replace_project_glossary' not in source


def test_alignment_term_qc_ui_highlights_problem_nodes_and_rechecks_after_overlay():
    # Проверяет, что findings влияют на source/target visual state, а link/unlink перечитывает revision и QC.
    source = read_feature_source(ALIGNMENT_UI)
    assert 'issue_level=self._node_issue_level("source", source_id)' in source
    assert 'issue_level=self._node_issue_level("target", target_id)' in source
    assert 'self.load_revision(self._revision_id)' in source
    assert 'self._refresh_term_qc()' in source
