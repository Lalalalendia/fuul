from __future__ import annotations

import json

from full_cycle_app.boosty.diagnostics import BoostyRunJournal, latest_boosty_log, boosty_logs_dir


def test_operation_log_is_append_only_sanitized_and_without_chapter_text(tmp_path):
    journal = BoostyRunJournal(tmp_path / 'projects.sqlite3', mode='single', account_id=2, project_id=15)
    journal.record('post_started', post_id=123, part_number=9, body_chars=99500, lines=301)
    journal.record('post_error', post_id=123, stage='schedule', error_type='TimeoutError',
                   error_message='Login failed at https://boosty.to/login?token=SECRET')
    journal.record('post_confirmed', url='https://boosty.to/ranobemen/posts/1234567890abc?token=SECRET')
    values = [json.loads(line) for line in journal.path.read_text('utf-8').splitlines()]
    assert [value['event'] for value in values] == ['run_started', 'post_started', 'post_error', 'post_confirmed']
    assert values[1]['body_chars'] == 99500
    assert values[3]['url'] == 'https://boosty.to/ranobemen/posts/1234567890abc'
    assert 'SECRET' not in journal.path.read_text('utf-8')
    assert latest_boosty_log(tmp_path / 'projects.sqlite3') == journal.path
    assert journal.path.parent == boosty_logs_dir(tmp_path / 'projects.sqlite3')


def test_log_filters_unknown_fields_to_prevent_accidental_text_dump(tmp_path):
    journal = BoostyRunJournal(tmp_path / 'projects.sqlite3', mode='form_test', account_id=1, project_id=9)
    journal.record('safe', body_text='PRIVATE CHAPTER', cookie='PRIVATE COOKIE', context='PRIVATE CONTEXT')
    assert 'PRIVATE' not in journal.path.read_text('utf-8')
