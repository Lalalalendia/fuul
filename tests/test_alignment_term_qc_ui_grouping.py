from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ALIGNMENT_UI = ROOT / 'src' / 'full_cycle_app' / 'quality' / 'ui' / 'alignment_review.py'


def test_alignment_term_qc_ui_groups_duplicate_messages_without_dropping_raw_navigation():
    # Проверяет, что одинаковые findings сворачиваются визуально, но навигация остаётся привязана к raw issue indexes.
    source = ALIGNMENT_UI.read_text(encoding='utf-8')
    assert 'def _term_issue_group_key' in source
    assert 'suffix = f" ×{len(indices)}"' in source
    assert 'self._term_issue_row_by_index[index] = row' in source
    assert 'self._term_issue_row_by_index.get(issue_index, -1)' in source
