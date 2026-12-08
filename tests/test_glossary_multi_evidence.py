import json
import sqlite3
import sys
import types

from full_cycle_app.translation.gemini.utils.glossary_discovery import build_canonization_target


def _install_pyqt_stub() -> None:
    # queue.glossary imports the tiny QThread wrapper, but these tests only exercise pure SQLite merge logic.
    if 'PyQt6.QtCore' in sys.modules:
        return
    pyqt6 = types.ModuleType('PyQt6')
    qtcore = types.ModuleType('PyQt6.QtCore')

    class _QThread:
        pass

    def _pyqt_signal(*_args, **_kwargs):
        return object()

    qtcore.QThread = _QThread
    qtcore.pyqtSignal = _pyqt_signal
    pyqt6.QtCore = qtcore
    sys.modules['PyQt6'] = pyqt6
    sys.modules['PyQt6.QtCore'] = qtcore


def _candidate(original: str, chapter: str, evidence: str, entity_type: str = 'Character') -> dict:
    return {
        'original': original,
        'type': entity_type,
        'evidence': evidence,
        'chapter_path': chapter,
        'evidence_start': 0,
        'evidence_end': len(evidence),
    }


def test_build_canonization_target_keeps_primary_and_adds_two_contexts() -> None:
    candidate = _candidate('羅蘭', 'chapter_001.xhtml', '羅蘭走進大廳。')
    candidate['additional_evidence'] = [
        {'type': 'Character', 'chapter_path': 'chapter_017.xhtml', 'evidence': '眾人稱羅蘭為團長。'},
        {'type': 'Character', 'chapter_path': 'chapter_044.xhtml', 'evidence': '羅蘭回答了他的問題。'},
    ]

    payload = json.loads(build_canonization_target([candidate]))

    assert payload['羅蘭']['chapter'] == 'chapter_001.xhtml'
    assert payload['羅蘭']['evidence'] == '羅蘭走進大廳。'
    assert payload['羅蘭']['additional_contexts'] == [
        {'type': 'Character', 'evidence': '眾人稱羅蘭為團長。', 'chapter': 'chapter_017.xhtml'},
        {'type': 'Character', 'evidence': '羅蘭回答了他的問題。', 'chapter': 'chapter_044.xhtml'},
    ]


def test_global_dedupe_keeps_earliest_candidate_and_prefers_other_chapters_for_evidence() -> None:
    _install_pyqt_stub()
    try:
        from full_cycle_app.translation.gemini.core.queue.glossary import GlossaryOperations
        from full_cycle_app.translation.gemini.core.queue.helpers import _decode_payload, _encode_payload
    finally:
        # Do not make unrelated tests believe a real PyQt6 installation exists.
        sys.modules.pop('PyQt6.QtCore', None)
        sys.modules.pop('PyQt6', None)

    conn = sqlite3.connect(':memory:')
    conn.row_factory = sqlite3.Row
    conn.execute(
        '''CREATE TABLE tasks (
               task_id TEXT PRIMARY KEY,
               payload TEXT NOT NULL,
               status TEXT NOT NULL,
               sequence INTEGER NOT NULL,
               task_type TEXT NOT NULL
           )'''
    )
    conn.execute(
        '''CREATE TABLE glossary_discovery_results (
               id INTEGER PRIMARY KEY AUTOINCREMENT,
               task_id TEXT NOT NULL,
               candidate_order INTEGER NOT NULL,
               normalized_original TEXT NOT NULL,
               partial INTEGER NOT NULL DEFAULT 0,
               candidate_json TEXT NOT NULL
           )'''
    )

    discoveries = [
        ('d1', 1, _candidate('羅蘭', 'chapter_001.xhtml', '羅蘭走進大廳。')),
        ('d2', 2, _candidate('羅蘭', 'chapter_001.xhtml', '羅蘭坐在窗邊。')),
        ('d3', 3, _candidate('羅蘭', 'chapter_017.xhtml', '眾人稱羅蘭為團長。')),
        ('d4', 4, _candidate('羅蘭', 'chapter_044.xhtml', '羅蘭回答了他的問題。')),
        ('d5', 5, _candidate('世界樹', 'chapter_050.xhtml', '世界樹正在甦醒。', 'System')),
    ]
    for task_id, sequence, candidate in discoveries:
        payload = ('glossary_batch_task', 'book.epub', (candidate['chapter_path'],), {'phase': 'discovery'})
        conn.execute(
            'INSERT INTO tasks(task_id, payload, status, sequence, task_type) VALUES (?, ?, ?, ?, ?)',
            (task_id, _encode_payload(payload), 'completed', sequence, 'glossary_batch_task'),
        )
        conn.execute(
            '''INSERT INTO glossary_discovery_results
               (task_id, candidate_order, normalized_original, partial, candidate_json)
               VALUES (?, ?, ?, ?, ?)''',
            (task_id, 0, candidate['original'], 0, json.dumps(candidate, ensure_ascii=False)),
        )

    stats = GlossaryOperations()._enqueue_glossary_canonization_if_ready_in_conn(conn, batch_size=50)

    assert stats['ready'] is True
    assert stats['occurrences'] == 5
    assert stats['unique'] == 2
    assert stats['duplicates'] == 3
    assert stats['multi_evidence_terms'] == 1
    assert stats['evidence_contexts'] == 4

    row = conn.execute(
        "SELECT payload FROM tasks WHERE status = 'pending' AND task_type = 'glossary_batch_task' ORDER BY sequence DESC LIMIT 1"
    ).fetchone()
    payload = _decode_payload(row['payload'])
    metadata = payload[3]
    roland = next(candidate for candidate in metadata['candidates'] if candidate['original'] == '羅蘭')

    # First occurrence is still authoritative; the extra slots are used for book-wide context only.
    assert roland['chapter_path'] == 'chapter_001.xhtml'
    assert roland['evidence'] == '羅蘭走進大廳。'
    assert [item['chapter_path'] for item in roland['additional_evidence']] == [
        'chapter_017.xhtml',
        'chapter_044.xhtml',
    ]
    assert payload[2] == ['chapter_001.xhtml', 'chapter_017.xhtml', 'chapter_044.xhtml', 'chapter_050.xhtml']
