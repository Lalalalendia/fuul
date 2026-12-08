from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ALIGNMENT_UI = ROOT / 'src' / 'full_cycle_app' / 'quality' / 'ui' / 'alignment_review.py'


def test_alignment_review_uses_compact_order_preserving_layout():
    # Проверяет, что UI делегирует геометрию pure layout helper и не добавляет drag/reorder source/target карточек.
    source = ALIGNMENT_UI.read_text(encoding='utf-8')
    assert 'build_alignment_positions' in source
    assert 'source_gap=3.0, target_gap=1.0' in source
    assert 'height = max(34.0' in source
    assert 'setFlag(QGraphicsRectItem.GraphicsItemFlag.ItemIsMovable' not in source


def test_alignment_review_highlights_terms_inside_cards():
    # Проверяет inline term-QC highlighting внутри source/target текста, а не только цвет рамки карточки.
    source = ALIGNMENT_UI.read_text(encoding='utf-8')
    assert '_highlight_terms_html' in source
    assert 'background-color:#FFE082' in source
    assert 'highlights=self._issue_highlights("source", source_id)' in source
    assert 'highlights=self._issue_highlights("target", target_id)' in source


def test_alignment_review_has_previous_next_problem_navigation():
    # Проверяет явную навигацию по term-QC findings с прокруткой к выбранной source/target паре.
    source = ALIGNMENT_UI.read_text(encoding='utf-8')
    assert 'QPushButton("◀ Проблема")' in source
    assert 'QPushButton("Проблема ▶")' in source
    assert 'def _goto_term_issue' in source
    assert 'self.view.ensureVisible' in source
