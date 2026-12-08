"""Regression tests for optional ads during file reupload (no real browser needed)."""
from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest

from full_cycle_app.advertising.block import build_ad_block, AD_BLOCK_MARKER
from full_cycle_app.storage.store import ProjectStore

ROOT = Path(__file__).resolve().parents[1] / 'src' / 'full_cycle_app'


def get_worker_methods(fake_build, fake_upsert):
    src = (ROOT / 'publishing/chapter_maintenance.py').read_text(encoding='utf-8')
    tree = ast.parse(src)
    worker = next(x for x in tree.body if isinstance(x, ast.ClassDef)
                  and x.name == 'RulateChapterMaintenanceWorker')
    required = {'_apply_selected_file_ad', '_reupload_many'}
    members = [x for x in worker.body if isinstance(x, ast.FunctionDef) and x.name in required]
    assert len(members) == len(required)
    scope = {'Any': Any, 'build_ad_block': fake_build, 'upsert_ad_fragment': fake_upsert}
    exec(compile(ast.Module(body=members, type_ignores=[]), str(ROOT / 'publishing/chapter_maintenance.py'), 'exec'), scope)
    return scope


class Signal:
    def __init__(self, name, events):
        self.name, self.events = name, events

    def emit(self, value):
        self.events.append((self.name, value))


def make_worker(*, ads_free, ads_paid, statuses, upsert_fail=None, file_mode=True):
    events = []

    def build(pool, *, seed_text, limit):
        events.append(('build', seed_text, len(pool), limit))
        return f'<!-- {AD_BLOCK_MARKER} -->', [{'id': 88, 'rulate_book_id': 88}]

    def upsert(page, html, *, ensure_running):
        ensure_running()
        events.append(('upsert', page, html))
        if upsert_fail is not None:
            raise RuntimeError(upsert_fail)
        return 'replace'

    ns = get_worker_methods(build, upsert)

    class Worker:
        _reupload_many = ns['_reupload_many']
        _apply_selected_file_ad = ns['_apply_selected_file_ad']

        def __init__(self):
            self._ads_free = ads_free
            self._ads_paid = ads_paid
            self._ad_pool = [{'id': 88, 'rulate_book_id': 88}]
            self.delay_sec = 0.0
            self._running = True
            self.log = Signal('log', events)
            self.chapter_succeeded = Signal('chapter_succeeded', events)
            self.chapter_ad_saved = Signal('chapter_ad_saved', events)
            self.chapter_ad_failed = Signal('chapter_ad_failed', events)
            self.progress = Signal('progress', events)
            self.payloads = [
                {'rulate_chapter_id': idx + 1, 'chapter_url': f'https://tl.rulate.ru/book/99/{idx + 1}',
                 'is_paid': not status, **({'file_reupload': {'title': 'title', 'html': 'body'}} if file_mode else {})}
                for idx, status in enumerate(statuses)
            ]

        def _check(self):
            if not self._running:
                raise InterruptedError('stopped')

        def _wait_between_chapters(self):
            events.append(('wait',))

        def _reupload(self, page, payload, *, position, total):
            events.append(('reupload', payload['rulate_chapter_id']))
            return {'rulate_chapter_id': payload['rulate_chapter_id'],
                    'remote_is_paid': payload['rulate_chapter_id'] % 2 == 0}

    return Worker(), events


def signals(events, name):
    return [event[1] for event in events if event[0] == name]


def test_free_only_creates_ads_for_remote_free_chapters_even_if_local_status_stale():
    worker, events = make_worker(ads_free=True, ads_paid=False, statuses=[True, True, True])
    result = worker._reupload_many('page')
    assert result['rulate_chapter_ids'] == [1, 2, 3]
    assert len(signals(events, 'chapter_succeeded')) == 3
    assert [v['rulate_chapter_id'] for v in signals(events, 'chapter_ad_saved')] == [1, 3]
    assert all(v['action'] == 'replace' and AD_BLOCK_MARKER in v['ad_html']
               for v in signals(events, 'chapter_ad_saved'))
    assert len(signals(events, 'upsert')) == 2


def test_paid_only_and_no_ads_mode_skip_correctly():
    for free, paid, expected in [(False, True, [2]), (False, False, [])]:
        worker, events = make_worker(ads_free=free, ads_paid=paid, statuses=[False, False, False])
        assert worker._reupload_many('page')['rulate_chapter_ids'] == [1, 2, 3]
        assert [v['rulate_chapter_id'] for v in signals(events, 'chapter_ad_saved')] == expected
        assert len(signals(events, 'upsert')) == len(expected)


def test_old_manual_reupload_does_not_add_ads_even_with_non_default_policy():
    worker, events = make_worker(ads_free=True, ads_paid=True, statuses=[True], file_mode=False)
    worker._reupload_many('page')
    assert not signals(events, 'chapter_ad_saved')
    assert not signals(events, 'upsert')


def test_ad_save_failure_does_not_turn_persisted_chapter_into_failure():
    worker, events = make_worker(ads_free=True, ads_paid=True, statuses=[True, False], upsert_fail='editor refused')
    result = worker._reupload_many('page')
    assert result['rulate_chapter_ids'] == [1, 2]
    assert not result['failed_chapters']
    assert len(signals(events, 'chapter_succeeded')) == 2
    assert len(signals(events, 'chapter_ad_failed')) == 2


def test_ad_http429_aborts_remaining_batch_after_persisting_chapter():
    worker, events = make_worker(ads_free=True, ads_paid=True, statuses=[True, False], upsert_fail='HTTP 429')
    with pytest.raises(RuntimeError, match='429'):
        worker._reupload_many('page')
    assert signals(events, 'reupload') == [1]
    assert len(signals(events, 'chapter_succeeded')) == 1
    assert len(signals(events, 'chapter_ad_failed')) == 1


def test_missing_remote_paid_flag_falls_back_to_local_snapshot():
    worker, events = make_worker(ads_free=False, ads_paid=True, statuses=[True])
    payload = worker.payloads[0]
    worker._apply_selected_file_ad('page', payload,
                                   {'rulate_chapter_id': 1, 'remote_is_paid': None})
    assert not signals(events, 'upsert')  # local is_paid was false
    payload['is_paid'] = 1
    worker._apply_selected_file_ad('page', payload,
                                   {'rulate_chapter_id': 1, 'remote_is_paid': None})
    assert len(signals(events, 'chapter_ad_saved')) == 1


def test_gui_controller_and_publisher_carry_free_paid_choices_through_both_paths():
    dialog = (ROOT / 'projects/ui/file_reupload.py').read_text(encoding='utf-8')
    runtime = (ROOT / 'ui/main_window/rulate.py').read_text(encoding='utf-8')
    maintenance = (ROOT / 'publishing/chapter_maintenance.py').read_text(encoding='utf-8')
    chapter_upload = (ROOT / 'publishing/chapter_upload.py').read_text(encoding='utf-8')
    for key in ['project_card.reupload.ads_free', 'project_card.reupload.ads_paid']:
        assert key in dialog
    assert 'def confirmed_ad_options(' in dialog
    assert 'ads_free, ads_paid = mapping.confirmed_ad_options()' in runtime
    assert '"ads_free": ads_free, "ads_paid": ads_paid' in runtime
    assert 'ads_free=bool(pending.get("ads_free", False))' in runtime
    assert 'ads_paid=bool(pending.get("ads_paid", False))' in runtime
    assert 'ads_free=bool(data.get("ads_free", False))' in runtime
    assert 'ads_paid=bool(data.get("ads_paid", False))' in runtime
    assert 'list_ad_projects(exclude_project_id=pid)' in maintenance
    assert 'chapter_ad_saved.connect(self._on_chapter_ad_saved)' in maintenance
    assert 'chapter_ad_failed.connect(self._on_chapter_ad_failed)' in maintenance
    assert 'return remote_is_paid' in chapter_upload
    assert 'upsert_ad_fragment(page, ad_html, ensure_running=self._check)' in maintenance


def test_successful_reupload_ad_receipt_is_written_to_existing_ledger(tmp_path):
    store = ProjectStore(tmp_path / 'projects.sqlite3')
    try:
        aid = store.add_account(login='reupload_ads', site_user_id=8)
        owner = store.add_project(account_id=aid, rulate_book_id=99, rulate_url='https://tl.rulate.ru/book/99', title_ru='Owner')
        advertised = store.add_project(account_id=aid, rulate_book_id=88, rulate_url='https://tl.rulate.ru/book/88', title_ru='Ad')
        store.update_project_cover(advertised, 'https://img.example/88.png')
        store.replace_rulate_chapter_snapshot(owner, [{
            'rulate_chapter_id': 1, 'chapter_title': 'First',
            'chapter_url': 'https://tl.rulate.ru/book/99/1', 'toc_order': 1,
        }])
        pool = store.list_ad_projects(exclude_project_id=owner)
        assert any(int(x['id']) == advertised for x in pool)
        html, chosen = build_ad_block(pool, seed_text='https://tl.rulate.ru/book/99/1')
        row_id = store.upsert_chapter_ad(owner_project_id=owner,
                                         rulate_chapter_id=1,
                                         chapter_url='https://tl.rulate.ru/book/99/1',
                                         ad_html=html, chosen_projects=chosen,
                                         needs_regen=False, last_action='replace')
        assert row_id > 0
        row = store._conn.execute('SELECT needs_regen, last_action FROM chapter_ads WHERE id = ?', (row_id,)).fetchone()
        assert tuple(row) == (0, 'replace')
    finally:
        store.close()
