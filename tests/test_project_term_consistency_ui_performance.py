from pathlib import Path

from source_contracts import read_feature_source


ROOT = Path(__file__).resolve().parents[1]
CONSISTENCY_UI = ROOT / 'src' / 'full_cycle_app' / 'quality' / 'ui' / 'term_consistency.py'


def test_consistency_evidence_ui_pages_large_results_in_bounded_chunks():
    # Source contract: a selected term cannot materialize an unbounded evidence QTableWidget in one GUI turn.
    source = read_feature_source(CONSISTENCY_UI)
    assert '_EVIDENCE_PAGE_SIZE = 250' in source
    assert 'evidence_rows = self._evidence_rows[start:end]' in source
    assert 'self.evidence_prev_button' in source
    assert 'self.evidence_next_button' in source


def test_consistency_tables_keep_heavy_payload_only_on_anchor_cells():
    # Avoid copying large term/evidence dict payloads into every cell of wide QTableWidgets.
    source = read_feature_source(CONSISTENCY_UI)
    assert 'if col == 0:\n                        item.setData(_TERM_ROLE, term)' in source
    assert 'if col == 0:\n                        item.setData(_EVIDENCE_ROLE, evidence)' in source
