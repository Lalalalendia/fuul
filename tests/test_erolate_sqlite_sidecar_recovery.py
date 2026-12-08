"""Regression for an uncaught database is locked in ErolateTab._ad_review."""
from __future__ import annotations

import ast
import sqlite3
from pathlib import Path

from full_cycle_app.erolate.repository import ErolateStore
from full_cycle_app.linked_network.repository import NetworkStore
from full_cycle_app.storage.backup import DatabaseBackupManager


def test_migrates_legacy_erolate_state_once_without_touching_old_database(tmp_path):
    main = tmp_path / 'projects.sqlite3'
    old = ErolateStore(main)
    link = old.add_link(rulate_account_id=3, erolate_user_id=559)
    old.sync_books(link, [{'book_id': 2052, 'title': 'Первая'},
                          {'book_id': 2130, 'title': 'Вторая'}])
    old.set_match(link, 101, 2052)
    old.mark_ad(link_id=link, project_id=101, rulate_chapter_id=9876,
                erolate_book_id=2052, html_hash='old', status='review',
                error='Реклама требует проверки', advertised_book_ids=[2052, 2130])
    old.close()

    sidecar = tmp_path / 'erolate.sqlite3'
    store = ErolateStore(sidecar, legacy_path=main)
    assert store.list_links()[0]['id'] == link
    assert store.list_matches(link)[0]['book_id'] == 2052
    assert store.get_ad_states(link)[101][0]['status'] == 'review'
    assert store.get_ad_states(link)[101][0]['advertised_book_ids'] == [2052, 2130]
    store.mark_ad(link_id=link, project_id=101, rulate_chapter_id=9876,
                  erolate_book_id=2052, html_hash='new', status='done')
    store.close()

    again = ErolateStore(sidecar, legacy_path=main)
    assert again.get_ad_states(link)[101][0]['status'] == 'done'
    assert again.get_ad_states(link)[101][0]['advertised_book_ids'] == [2052, 2130]
    again.close()
    # Original ledger remains as a recovery source, unchanged by the sidecar.
    legacy = ErolateStore(main)
    assert legacy.get_ad_states(link)[101][0]['status'] == 'review'
    legacy.close()


def test_erolate_status_write_not_blocked_by_projects_writer(tmp_path):
    main = tmp_path / 'projects.sqlite3'
    sidecar = tmp_path / 'erolate.sqlite3'
    old = ErolateStore(main)
    link = old.add_link(rulate_account_id=3, erolate_user_id=559)
    old.close()
    store = ErolateStore(sidecar, legacy_path=main)
    external = sqlite3.connect(main, timeout=.1)
    external.execute('BEGIN IMMEDIATE')
    try:
        # This was the actual exception path on the user's Windows installation.
        store.mark_ad(link_id=link, project_id=810, rulate_chapter_id=1001,
                      erolate_book_id=2052, html_hash='h1', status='review',
                      error='Не удалось открыть source mode')
        row = store.get_ad_states(link)[810][0]
        assert row['status'] == 'review'
        assert 'source mode' in row['last_error']
    finally:
        external.rollback()
        external.close()
        store.close()


def test_network_migration_and_writes_independent_of_projects_lock(tmp_path):
    main = tmp_path / 'projects.sqlite3'
    legacy = NetworkStore(main)
    legacy.confirmed_add('erolate', 559, 2130, 2052)
    legacy.mark_snapshot('erolate', 559, 2130, [2052], 'initial')
    legacy.close()
    sidecar = tmp_path / 'connected_network.sqlite3'
    network = NetworkStore(sidecar, legacy_path=main)
    assert network.managed('erolate', 559) == {2130: {2052}}
    external = sqlite3.connect(main, timeout=.1)
    external.execute('BEGIN IMMEDIATE')
    try:
        network.confirmed_add('erolate', 559, 2130, 2100)
        network.mark_snapshot('erolate', 559, 2130, [2052, 2100], 'next')
        assert network.managed('erolate', 559) == {2130: {2052, 2100}}
    finally:
        external.rollback()
        external.close()
        network.close()
    again = NetworkStore(sidecar, legacy_path=main)
    assert again.managed('erolate', 559) == {2130: {2052, 2100}}
    again.close()


def test_new_sidecars_are_in_normal_backup(tmp_path):
    main = tmp_path / 'projects.sqlite3'
    main.touch()
    ErolateStore(tmp_path / 'erolate.sqlite3').close()
    NetworkStore(tmp_path / 'connected_network.sqlite3').close()
    manager = DatabaseBackupManager(tmp_path)
    names = {p.name for p in manager.discover_databases()}
    assert {'projects.sqlite3', 'erolate.sqlite3', 'connected_network.sqlite3'} <= names
    backup = manager.create_backup(reason='manual', skip_if_unchanged=False)
    assert backup is not None
    assert backup.database_count == 3


def test_gui_sqlite_signal_failures_are_caught_and_stopped():
    ui = (Path(__file__).parents[1] / 'src/full_cycle_app/erolate/ui.py').read_text()
    tree = ast.parse(ui)
    funcs = {node.name: node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)}
    assert {'_record_ad_status', '_ad_done', '_ad_review', '_verified_present', '_verified_missing'} <= funcs.keys()
    body = ast.get_source_segment(ui, funcs['_record_ad_status'])
    assert 'except sqlite3.Error' in body
    assert 'self.stop_worker()' in body
    assert 'status=status' in body
