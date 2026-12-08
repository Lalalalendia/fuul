"""Worker statuses and no silent duplicates, with fake Chrome/no network."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta
import importlib.util
import sys
import types

import pytest

from full_cycle_app.boosty.browser import (
    BoostyCancelledBeforePublish, BoostyPublishUncertainError, BoostyPublishResult,
)


class FakeSignal:
    def __init__(self):
        self.events = []

    def connect(self, callback):
        self._callback = callback

    def emit(self, *value):
        self.events.append(value)


class FakeSignalDescriptor:
    def __set_name__(self, owner, name):
        self.name = name

    def __get__(self, instance, owner):
        if instance is None:
            return self
        if self.name not in instance.__dict__:
            instance.__dict__[self.name] = FakeSignal()
        return instance.__dict__[self.name]


class FakeQThread:
    def __init__(self, parent=None):
        self.parent = parent


class FakeStore:
    def __init__(self):
        self.statuses = []
        self.auth = []

    def set_boosty_post_status(self, post_id, *, status, **kwargs):
        self.statuses.append((post_id, status, kwargs))

    def set_boosty_account_auth_status(self, account_id, state):
        self.auth.append((account_id, state))


@contextmanager
def fake_profile(*_args, **_kwargs):
    class Page:
        def set_default_timeout(self, _value):
            pass
    yield None, Page()


@pytest.fixture
def worker_module(monkeypatch):
    worker_spec = importlib.util.find_spec('full_cycle_app.boosty.worker')
    core = types.ModuleType('PyQt6.QtCore')
    core.QThread = FakeQThread
    core.pyqtSignal = lambda *_args: FakeSignalDescriptor()
    pyqt = types.ModuleType('PyQt6')
    pyqt.QtCore = core
    monkeypatch.setitem(sys.modules, 'PyQt6', pyqt)
    monkeypatch.setitem(sys.modules, 'PyQt6.QtCore', core)
    spec = importlib.util.spec_from_file_location('full_cycle_app.boosty._worker_test_v3', worker_spec.origin)
    module = importlib.util.module_from_spec(spec)
    # Old worker import may be available as a Python file but not importable when no Qt is installed.
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, 'managed_chrome_profile', fake_profile)
    return module


def make_worker(module, fake_client):
    module.BoostyWebClient = fake_client
    future = (datetime.now() + timedelta(days=4)).isoformat(timespec='minutes')
    store = FakeStore()
    worker = module.BoostyQueueWorker(
        account={'id': 1, 'creator_slug': 'ranobemen', 'profile_dir': '/unused'},
        posts=[{'id': 7, 'title': 'Book(4)', 'body_text': 'Глава 1\n\nТекст',
                'scheduled_at': future, 'access_mode': 'public', 'part_number': 4,
                'first_chapter_index': 1, 'last_chapter_index': 2, 'account_id': 1}],
        store=store,
    )
    return worker, store


def test_cancel_before_publish_click_restores_ready(worker_module):
    class Client:
        def __init__(self, *_args, **_kwargs):
            self.last_stage = 'body_complete'
        def publish_post(self, **_kwargs):
            raise BoostyCancelledBeforePublish('stopped')
    worker, store = make_worker(worker_module, Client)
    worker.run()
    assert [row[1] for row in store.statuses] == ['uploading', 'ready']
    assert len(worker.completed.events) == 1
    assert worker.completed.events[0][0]['uploaded'] == 0
    assert not worker.post_failed.events


def test_unknown_result_never_reenters_ready(worker_module):
    class Client:
        def __init__(self, *_args, **_kwargs):
            self.last_stage = 'publish_click'
        def publish_post(self, **_kwargs):
            raise BoostyPublishUncertainError('no remote confirmation')
    worker, store = make_worker(worker_module, Client)
    worker.run()
    assert [row[1] for row in store.statuses] == ['uploading', 'uncertain']
    assert not store.statuses[-1][2]['increment_retry']
    assert worker.post_failed.events[0][0]['status'] == 'uncertain'


def test_success_records_remote_permalink(worker_module):
    class Client:
        def __init__(self, *_args, **_kwargs):
            self.last_stage = 'publish_confirmed'
        def publish_post(self, **_kwargs):
            return BoostyPublishResult('https://boosty.to/ranobemen/posts/abcdefghijklmnop', True)
    worker, store = make_worker(worker_module, Client)
    worker.run()
    assert [row[1] for row in store.statuses] == ['uploading', 'scheduled']
    assert store.statuses[-1][2]['confirmation_method'] == 'browser'
    assert worker.completed.events[0][0]['uploaded'] == 1
