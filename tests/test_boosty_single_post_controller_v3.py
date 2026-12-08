"""Controller selection can be tested without starting PyQt/Chrome on CI."""
from __future__ import annotations

from datetime import datetime, timedelta
import importlib.util
import sys
import types

import pytest


class DummySignal:
    def __init__(self):
        self.actions = []

    def connect(self, callback):
        self.actions.append(callback)

    def emit(self, *args):
        for action in self.actions:
            action(*args)


class DummyQtObject:
    def __init__(self, parent=None):
        self.parent = parent


class DummyWorker:
    latest = None

    def __init__(self, **kwargs):
        self.arguments = kwargs
        self.status = DummySignal()
        self.auth_status = DummySignal()
        self.progress = DummySignal()
        self.post_succeeded = DummySignal()
        self.post_failed = DummySignal()
        self.completed = DummySignal()
        self.failed = DummySignal()
        self.finished = DummySignal()
        DummyWorker.latest = self

    def isRunning(self):
        return False

    def start(self):
        pass


@pytest.fixture
def controller_type(monkeypatch):
    from full_cycle_app.boosty import browser

    core = types.ModuleType('PyQt6.QtCore')
    core.QObject = DummyQtObject
    core.pyqtSignal = lambda *_args: DummySignal()
    pyqt = types.ModuleType('PyQt6')
    pyqt.QtCore = core
    fake_worker = types.ModuleType('full_cycle_app.boosty.worker')
    for name in ('BoostyQueueWorker', 'BoostyFormTestWorker', 'BoostyProfileWorker', 'BoostyLevelSyncWorker'):
        setattr(fake_worker, name, DummyWorker)
    monkeypatch.setitem(sys.modules, 'PyQt6', pyqt)
    monkeypatch.setitem(sys.modules, 'PyQt6.QtCore', core)
    monkeypatch.setitem(sys.modules, 'full_cycle_app.boosty.worker', fake_worker)
    from full_cycle_app.boosty import controller as module
    spec = importlib.util.spec_from_file_location('full_cycle_app.boosty.controller_test_v3', module.__file__)
    copy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(copy)
    return copy.BoostyController


class Store:
    def __init__(self, tmp_path):
        self.db_path = tmp_path / 'projects.sqlite3'
        future = (datetime.now() + timedelta(days=3)).isoformat(timespec='minutes')
        past = (datetime.now() - timedelta(days=2)).isoformat(timespec='minutes')
        self.posts = [
            dict(id=101, project_id=4, account_id=7, status='ready', scheduled_at=future),
            dict(id=102, project_id=4, account_id=7, status='ready', scheduled_at=past),
            dict(id=103, project_id=4, account_id=8, status='ready', scheduled_at=future),
            dict(id=201, project_id=5, account_id=7, status='ready', scheduled_at=future),
        ]

    def get_boosty_project_settings(self, pid):
        return dict(account_id=7) if pid == 4 else None

    def get_boosty_account(self, account_id):
        return dict(id=account_id, creator_slug='ranobemen', profile_dir='/tmp/boosty') if account_id == 7 else None

    def list_boosty_posts(self, *, project_id, statuses):
        return [x for x in self.posts if x['project_id'] == project_id and x['status'] in statuses]

    def require_boosty_book_account(self, project_id, account_id):
        assert account_id == 7


def test_single_post_selection_ignores_other_posts_and_outdated_dates(controller_type, tmp_path):
    controller = controller_type(project_store=Store(tmp_path))
    controller.upload_project_queue(4, account_id=7, post_id=101)
    assert [p['id'] for p in DummyWorker.latest.arguments['posts']] == [101]
    assert DummyWorker.latest.arguments['journal'].path.is_file()
    assert 'single' in DummyWorker.latest.arguments['journal'].path.read_text('utf-8')
    assert controller.journal_path.endswith('.jsonl')


def test_invalid_or_wrong_account_post_cannot_start(controller_type, tmp_path):
    controller = controller_type(project_store=Store(tmp_path))
    with pytest.raises(ValueError, match='Нет готовых'):
        controller.upload_project_queue(4, account_id=7, post_id=103)
    with pytest.raises(ValueError, match='Нет готовых'):
        controller.upload_project_queue(4, account_id=7, post_id=201)


def test_bulk_queue_rejects_outdated_part_while_single_can_send_other(controller_type, tmp_path):
    controller = controller_type(project_store=Store(tmp_path))
    with pytest.raises(ValueError, match='устаревшее'):
        controller.upload_project_queue(4, account_id=7)
    controller.upload_project_queue(4, account_id=7, post_id=101)
    assert [p['id'] for p in DummyWorker.latest.arguments['posts']] == [101]
