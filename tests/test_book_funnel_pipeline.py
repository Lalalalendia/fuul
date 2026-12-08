"""Compatibility tests for funnel decisions and JSON export on existing SQLite."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from full_cycle_app.books.export import export_book_catalog_json
from full_cycle_app.books.funnel import set_funnel_stage
from full_cycle_app.books.portfolio import load_book_portfolio
from full_cycle_app.sources.china.repository import ChineseProjectsDatabase
from full_cycle_app.storage.store import ProjectStore


class BookFunnelTests(unittest.TestCase):
    def _make(self, root: Path, name='Original A', *, kind='full', remote_status='unknown'):
        location = {'full': root / 'source_parser' / 'china_projects.db',
                    'standalone': root / 'china_projects.sqlite3',
                    'external': root / 'external' / 'remote_catalog.sqlite3'}[kind]
        location.parent.mkdir(parents=True, exist_ok=True)
        db = ChineseProjectsDatabase(location)
        book_id = db.create_book(cn_title=name, ru_title='My Book',
                                 rulate_status=remote_status, chapter_count=3)
        db.add_or_update_source(book_id=book_id, domain='example.com',
            book_url=f'https://example.com/book/{book_id}',
            external_book_id=str(book_id), chapter_count=3, is_primary=True)
        db.replace_book_toc_entries(book_id=book_id,
            source_url=f'https://example.com/book/{book_id}',
            entries=[{'title': f'Chapter {i}', 'url': f'https://example.com/book/{book_id}/{i}'}
                     for i in range(1, 4)])
        db.close()
        return book_id, location

    def _target(self, root, *, kind='full', external=None):
        return next(b for b in load_book_portfolio(
            root, external_china_db=external).books
            if b['catalog'] == kind and b['project_id'] == 0)

    def test_old_schema_has_no_forced_migration_during_catalog_read(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            self._make(root)
            self.assertEqual(load_book_portfolio(root).books[0]['funnel_stage'], 'found')
            self.assertFalse((root / 'projects.sqlite3').exists())

    def test_stages_survive_restart_without_creating_rulate_projects(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            bid, source_db = self._make(root)
            original_sha = hashlib.sha256(source_db.read_bytes()).hexdigest()
            store = ProjectStore(root / 'projects.sqlite3')
            book = self._target(root)
            for stage in ('selected', 'active', 'paused', 'excluded', 'found'):
                book = self._target(root)
                changed, backup = set_funnel_stage(
                    store, data_dir=root, targets=[book], stage=stage)
                self.assertEqual(changed, 1)
                self.assertTrue(backup.is_file())
                self.assertEqual(load_book_portfolio(root).books[0]['funnel_stage'], stage)
            book = self._target(root)
            changed, backup = set_funnel_stage(
                store, data_dir=root, targets=[book], stage='found')
            self.assertEqual(changed, 0)
            self.assertIsNone(backup)
            store.close()
            store = ProjectStore(root / 'projects.sqlite3')
            self.assertEqual(load_book_portfolio(root).books[0]['funnel_stage'], 'found')
            self.assertEqual(len(store.list_projects()), 0)
            self.assertEqual(hashlib.sha256(source_db.read_bytes()).hexdigest(), original_sha)
            store.close()

    def test_rulate_status_defaults_can_be_overridden_without_catalog_writes(self):
        with TemporaryDirectory() as temp:
            root=Path(temp)
            self._make(root, remote_status='mine')
            store=ProjectStore(root / 'projects.sqlite3')
            book=self._target(root)
            self.assertEqual(book['funnel_stage'], 'selected')
            set_funnel_stage(store, data_dir=root, targets=[book], stage='found')
            self.assertEqual(self._target(root)['funnel_stage'], 'found')
            store.close()

    def test_project_selection_matches_legacy_automation_lifecycle(self):
        with TemporaryDirectory() as temp:
            root=Path(temp)
            store=ProjectStore(root / 'projects.sqlite3')
            aid=store.add_account(login='sensitive-account-login',site_user_id=99)
            pid=store.add_project(rulate_book_id=99,
                rulate_url='https://tl.rulate.ru/book/99',title_ru='Existing',account_id=aid)
            sid=store.add_or_update_source(project_id=pid,source_book_id=7,
                source_url='https://example.com/book/7',domain='example.com',
                external_book_id='7',toc_count=2)
            store.save_source_chapters(project_source_id=sid,chapters=[
                {'chapter_index':1,'chapter_title':'One','source_text':'raw'}])
            store.save_chapter_translation_edit(project_source_id=sid,chapter_index=1,
                translated_html='<p>translation</p>',translated_text='translation')
            project=load_book_portfolio(root).books[0]
            self.assertEqual(project['funnel_stage'],'active')
            changed,backup=set_funnel_stage(store,data_dir=root,targets=[project],stage='selected')
            self.assertEqual(changed,1)
            self.assertEqual(store.get_project(pid)['lifecycle_status'],'archive')
            self.assertEqual(load_book_portfolio(root).books[0]['funnel_stage'],'selected')
            with sqlite3.connect(backup) as old:
                self.assertEqual(old.execute('SELECT lifecycle_status FROM projects WHERE id=?',(pid,)).fetchone()[0],'active')
            project=next(b for b in load_book_portfolio(root).books if b['project_id']==pid)
            set_funnel_stage(store,data_dir=root,targets=[project],stage='active')
            self.assertEqual(store.get_project(pid)['lifecycle_status'],'active')
            with store._read_connection() as conn:
                self.assertEqual(conn.execute('SELECT translated_text FROM source_chapters').fetchone()[0],'translation')
                self.assertEqual(conn.execute('SELECT account_id FROM projects').fetchone()[0],aid)
            store.close()

    def test_external_and_standalone_same_numeric_ids_never_merge(self):
        with TemporaryDirectory() as temp:
            root=Path(temp)
            standalone,_=self._make(root,name='STANDALONE',kind='standalone')
            external,external_path=self._make(root,name='EXTERNAL',kind='external')
            self.assertEqual(standalone,external)
            store=ProjectStore(root / 'projects.sqlite3')
            items=load_book_portfolio(root,external_china_db=external_path).books
            self.assertEqual(len(items),2)
            a=next(x for x in items if x['catalog']=='standalone')
            b=next(x for x in items if x['catalog']=='external')
            set_funnel_stage(store,data_dir=root,targets=[a],stage='selected',external_china_db=external_path)
            set_funnel_stage(store,data_dir=root,targets=[b],stage='active',external_china_db=external_path)
            items=load_book_portfolio(root,external_china_db=external_path).books
            self.assertEqual({x['catalog']:x['funnel_stage'] for x in items},
                             {'standalone':'selected','external':'active'})
            store.close()

    def test_stale_catalog_identity_fails_closed(self):
        with TemporaryDirectory() as temp:
            root=Path(temp)
            bid,path=self._make(root)
            store=ProjectStore(root / 'projects.sqlite3')
            before=self._target(root)
            set_funnel_stage(store,data_dir=root,targets=[before],stage='selected')
            with sqlite3.connect(path) as conn:
                conn.execute('UPDATE books SET cn_title=? WHERE id=?',('REPLACED',bid))
            current=self._target(root)
            self.assertTrue(current['needs_review'])
            self.assertEqual(current['funnel_stage'],'found')
            with self.assertRaises(ValueError):
                set_funnel_stage(store,data_dir=root,targets=[before],stage='active')
            with self.assertRaises(ValueError):
                set_funnel_stage(store,data_dir=root,targets=[current],stage='active')
            store.close()

    def test_batch_transaction_rolls_back_all_on_database_error(self):
        with TemporaryDirectory() as temp:
            root=Path(temp)
            first,_=self._make(root)
            china=ChineseProjectsDatabase(root/'source_parser'/'china_projects.db')
            second=china.create_book(cn_title='Second')
            china.close()
            store=ProjectStore(root/'projects.sqlite3')
            candidates=[b for b in load_book_portfolio(root).books if b['catalog']=='full']
            self.assertEqual(len(candidates),2)
            with store._lock:
                store._conn.execute(
                    f"CREATE TRIGGER test_reject_second BEFORE INSERT ON book_funnel_choices "
                    f"WHEN NEW.catalog_book_id={second} BEGIN SELECT RAISE(ABORT,'test rollback'); END")
                store._conn.commit()
            with self.assertRaises(sqlite3.IntegrityError):
                set_funnel_stage(store,data_dir=root,targets=candidates,stage='selected')
            with store._read_connection() as conn:
                self.assertEqual(conn.execute('SELECT COUNT(*) FROM book_funnel_choices').fetchone()[0],0)
            store.close()

    def test_missing_external_file_is_not_created(self):
        with TemporaryDirectory() as temp:
            root=Path(temp)
            store=ProjectStore(root/'projects.sqlite3')
            missing=root/'missing.sqlite3'
            with self.assertRaises(ValueError):
                export_book_catalog_json(root,root/'catalog.json',external_china_db=missing)
            self.assertFalse(missing.exists())
            store.close()

    def test_export_all_and_filtered_json_without_credentials(self):
        with TemporaryDirectory() as temp:
            root=Path(temp)
            self._make(root,name='Alpha')
            db=ChineseProjectsDatabase(root/'source_parser'/'china_projects.db')
            db.create_book(cn_title='Beta',ru_title='Second')
            db.close()
            store=ProjectStore(root/'projects.sqlite3')
            aid=store.add_account(login='sensitive-account-login',site_user_id=21)
            pid=store.add_project(rulate_book_id=21,
                rulate_url='https://tl.rulate.ru/book/21',title_ru='Existing',account_id=aid)
            rows=load_book_portfolio(root).books
            self.assertEqual(len(rows),3)
            exported=root/'catalog.json'
            count=export_book_catalog_json(root,exported)
            self.assertEqual(count,3)
            data=json.loads(exported.read_text(encoding='utf-8'))
            self.assertEqual(data['book_count'],3)
            self.assertEqual(len(data['books']),3)
            rich=next(b for b in data['books'] if b.get('metadata',{}).get('cn_title')=='Alpha')
            self.assertEqual(len(rich['toc']),3)
            self.assertEqual(rich['toc'][0]['chapter_url'],'https://example.com/book/1/1')
            self.assertEqual(len(rich['sources']),1)
            self.assertNotIn('sensitive-account-login',exported.read_text(encoding='utf-8'))
            self.assertNotIn('cookies',exported.read_text(encoding='utf-8'))
            count=export_book_catalog_json(root,root/'selected.json',keys=['project:'+str(pid)])
            self.assertEqual(count,1)
            self.assertEqual(json.loads((root/'selected.json').read_text())['books'][0]['project_id'],pid)
            store.close()

    def test_export_failure_preserves_preexisting_destination(self):
        with TemporaryDirectory() as temp:
            root=Path(temp)
            self._make(root)
            store=ProjectStore(root/'projects.sqlite3')
            dest=root/'catalog.json'
            dest.write_bytes(b'{"old":true}')
            with self.assertRaises(ValueError):
                export_book_catalog_json(root,dest,keys=['nonexistent'])
            self.assertEqual(dest.read_bytes(),b'{"old":true}')
            self.assertEqual(list(root.glob('.*.partial')),[])
            store.close()

    def test_stale_selection_is_not_silently_overwritten(self):
        with TemporaryDirectory() as temp:
            root=Path(temp)
            self._make(root)
            store=ProjectStore(root/'projects.sqlite3')
            old=self._target(root)
            set_funnel_stage(store,data_dir=root,targets=[old],stage='selected')
            with self.assertRaises(ValueError):
                set_funnel_stage(store,data_dir=root,targets=[old],stage='active')
            self.assertEqual(self._target(root)['funnel_stage'],'selected')
            store.close()

    def test_old_project_status_change_is_checked_before_new_selection(self):
        with TemporaryDirectory() as temp:
            root=Path(temp)
            store=ProjectStore(root/'projects.sqlite3')
            aid=store.add_account(login='owner',site_user_id=61)
            pid=store.add_project(rulate_book_id=61,rulate_url='https://tl.rulate.ru/book/61',
                                  title_ru='old',account_id=aid)
            old=next(b for b in load_book_portfolio(root).books if b['project_id']==pid)
            store.set_project_lifecycle_status(pid,'archive')
            with self.assertRaises(ValueError):
                set_funnel_stage(store,data_dir=root,targets=[old],stage='active')
            self.assertEqual(store.get_project(pid)['lifecycle_status'],'archive')
            store.close()

    def test_json_export_refuses_database_path(self):
        with TemporaryDirectory() as temp:
            root=Path(temp)
            self._make(root)
            store=ProjectStore(root/'projects.sqlite3')
            original=(root/'projects.sqlite3').read_bytes()
            with self.assertRaises(ValueError):
                export_book_catalog_json(root,root/'projects.sqlite3')
            self.assertEqual((root/'projects.sqlite3').read_bytes(),original)
            store.close()

    def test_old_book_data_survives_additive_migration(self):
        with TemporaryDirectory() as temp:
            root=Path(temp)
            self._make(root)
            store=ProjectStore(root/'projects.sqlite3')
            aid=store.add_account(login='legacy',site_user_id=53)
            pid=store.add_project(rulate_book_id=53,
                rulate_url='https://tl.rulate.ru/book/53',title_ru='Old',account_id=aid)
            store.close()
            with sqlite3.connect(root/'projects.sqlite3') as db:
                db.execute('DROP TABLE book_funnel_choices')
            store=ProjectStore(root/'projects.sqlite3')
            self.assertEqual(store.get_project(pid)['title_ru'],'Old')
            self.assertEqual(load_book_portfolio(root).project_count,1)
            self.assertEqual(next(b for b in load_book_portfolio(root).books if b['project_id']==pid)['funnel_stage'],'active')
            store.close()


if __name__ == '__main__':
    unittest.main()
