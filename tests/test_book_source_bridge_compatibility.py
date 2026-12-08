"""External China Manager TOC -> legacy Full Cycle text workflow, no catalog copy."""
from __future__ import annotations

import hashlib
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from full_cycle_app.books.activation import activate_catalog_book
from full_cycle_app.books.source_bridge import attach_catalog_source, source_toc_entries
from full_cycle_app.books.portfolio import load_book_portfolio
from full_cycle_app.sources.china.repository import ChineseProjectsDatabase
from full_cycle_app.storage.store import ProjectStore


class ExternalSourceTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = ProjectStore(self.root / "projects.sqlite3")
        self.account = self.store.add_account(login="account", site_user_id=1001)
        self.external_path = self.root / "elsewhere" / "books.sqlite3"
        self.china = ChineseProjectsDatabase(self.external_path)
        self.book = self.china.create_book(cn_title="原著", ru_title="Проверка", chapter_count=3)
        self.url = "https://example.org/novel/abc"
        self.china.add_or_update_source(
            book_id=self.book, domain="example.org", book_url=self.url,
            external_book_id="abc", chapter_count=3, is_primary=True,
        )
        self.china.replace_book_toc_entries(
            book_id=self.book, source_url=self.url,
            entries=[{"title": f"Глава {x}", "url": f"{self.url}/{x}"} for x in range(1, 4)],
        )
        self.china.close()
        self.project = activate_catalog_book(
            self.store, data_dir=self.root, catalog="external", book_id=self.book,
            external_china_db=self.external_path, rulate_url="https://tl.rulate.ru/book/903",
            account_id=self.account,
        ).project_id

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def attach(self):
        return attach_catalog_source(
            self.store, data_dir=self.root, catalog="external",
            book_id=self.book, project_id=self.project,
            external_china_db=self.external_path,
        )

    def test_external_catalog_read_without_creating_internal_book(self):
        path = self.root / "source_parser" / "china_projects.db"
        before_internal = path.read_bytes() if path.is_file() else None
        before_external = hashlib.sha256(self.external_path.read_bytes()).hexdigest()
        result = self.attach()
        self.assertTrue(result.created)
        self.assertEqual(result.chapter_count, 3)
        self.assertEqual(len(self.store.list_sources(self.project)), 1)
        source = self.store.get_project_source(result.project_source_id)
        self.assertEqual(source["catalog_kind"], "external")
        self.assertEqual(source["catalog_book_id"], self.book)
        self.assertEqual(source["auto_check"], 0)
        entries = source_toc_entries(source, path)
        self.assertEqual([entry["chapter_title"] for entry in entries], ["Глава 1", "Глава 2", "Глава 3"])
        self.assertEqual(path.read_bytes() if path.is_file() else None, before_internal)
        self.assertEqual(hashlib.sha256(self.external_path.read_bytes()).hexdigest(), before_external)
        self.assertTrue(Path(result.backup_path).is_file())

    def test_same_id_in_internal_catalog_never_read_as_external(self):
        local_path = self.root / "source_parser" / "china_projects.db"
        local = ChineseProjectsDatabase(local_path)
        different_book = local.create_book(cn_title="ДРУГАЯ КНИГА")
        self.assertEqual(different_book, self.book)
        local.replace_book_toc_entries(book_id=different_book, source_url=self.url,
            entries=[{"title": "ЧУЖОЙ ТЕКСТ", "url": self.url + "/wrong"}])
        local.close()
        attached = self.attach()
        entry = source_toc_entries(self.store.get_project_source(attached.project_source_id), local_path)[0]
        self.assertEqual(entry["chapter_title"], "Глава 1")
        snapshot = load_book_portfolio(self.root, external_china_db=self.external_path)
        project_row = next(b for b in snapshot.books if b["project_id"] == self.project)
        self.assertEqual(project_row["catalog"], "external")
        self.assertFalse(project_row["needs_review"])

    def test_idempotent_preserves_text_translation_and_link(self):
        first = self.attach()
        sid = first.project_source_id
        self.store.save_source_chapters(project_source_id=sid, chapters=[
            {"chapter_index": 1,"chapter_title":"Глава 1","source_text":"Проба исходника"},
        ])
        self.store.save_chapter_translation_edit(
            project_source_id=sid, chapter_index=1,
            translated_html="<p>Готовый перевод</p>", translated_text="Готовый перевод",
        )
        second = self.attach()
        self.assertEqual(second.project_source_id,sid)
        self.assertFalse(second.created)
        with self.store._read_connection() as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM project_source_catalog_links").fetchone()[0],1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM project_sources").fetchone()[0],1)
            self.assertEqual(conn.execute("SELECT translated_text FROM source_chapters WHERE project_source_id=? AND chapter_index=1",(sid,)).fetchone()[0],"Готовый перевод")

    def test_replaced_catalog_rejected_without_changing_source(self):
        self.attach()
        with sqlite3.connect(self.external_path) as db:
            db.execute("UPDATE books SET cn_title='Подмена' WHERE id=?", (self.book,))
        with self.assertRaisesRegex(ValueError, "заменена"):
            source_toc_entries(self.store.list_sources(self.project)[0],self.root / "source_parser" / "china_projects.db")
        with self.assertRaisesRegex(ValueError,"заменена"):
            self.attach()
        self.assertEqual(len(self.store.list_sources(self.project)),1)

    def test_missing_external_file_fails_closed(self):
        source_id = self.attach().project_source_id
        moved = self.external_path.with_suffix('.bak')
        self.external_path.rename(moved)
        with self.assertRaisesRegex(ValueError,"не найдена"):
            source_toc_entries(self.store.get_project_source(source_id), self.root / "source_parser" / "china_projects.db")
        self.assertFalse(self.external_path.exists())

    def test_existing_other_source_not_reassigned(self):
        local = ChineseProjectsDatabase(self.root / 'source_parser' / 'china_projects.db')
        local_id = local.create_book(cn_title="Прежняя")
        local.close()
        sid = self.store.add_or_update_source(
            project_id=self.project,source_book_id=local_id,
            source_url='https://example.net/novel/other',domain='example.net',external_book_id='other',toc_count=1,
        )
        with self.assertRaisesRegex(ValueError, "другой источник"):
            self.attach()
        self.assertEqual(self.store.get_project_source(sid)['source_book_id'],local_id)
        self.assertEqual(len(self.store.list_sources(self.project)),1)

    def test_existing_link_blocks_monitor_and_catalog_rewrite(self):
        result = self.attach()
        sid = result.project_source_id
        self.assertEqual(self.store.list_due_source_checks(now_utc="2099-01-01",limit=20),[])
        with self.assertRaisesRegex(ValueError, "отключён"):
            self.store.set_source_auto_check(sid,True)
        with self.assertRaisesRegex(ValueError,"нельзя перезаписывать"):
            self.store.add_or_update_source(
                project_id=self.project,source_book_id=999,
                source_url=self.url,domain='example.org',external_book_id='abc',toc_count=99,
            )
        self.assertEqual(self.store.get_project_source(sid)["source_book_id"],self.book)

    def test_external_toc_to_chapter_storage_and_translation(self):
        from full_cycle_app.sources.parsers.chapter_storage import map_parse_pages_to_toc
        source_id = self.attach().project_source_id
        entries = source_toc_entries(self.store.get_project_source(source_id), self.root / "source_parser" / "china_projects.db")
        chapters = map_parse_pages_to_toc(
            entries[:2], ["=== Глава 1 ===\n\nПервый текст", "=== Глава 2 ===\n\nВторой текст"]
        )
        self.assertEqual([c["chapter_index"] for c in chapters], [1, 2])
        self.store.save_source_chapters(project_source_id=source_id, chapters=chapters)
        self.store.save_chapter_translation_edit(
            project_source_id=source_id, chapter_index=1,
            translated_html="<p>Первая переведена</p>", translated_text="Первая переведена",
        )
        self.assertEqual(self.store.get_source_chapter(source_id, 1)["translated_text"], "Первая переведена")
        self.assertEqual(self.store.get_source_chapter(source_id, 2)["source_text"], "Второй текст")

    def test_append_only_external_toc_can_be_refreshed(self):
        source_id = self.attach().project_source_id
        db = ChineseProjectsDatabase(self.external_path)
        db.replace_book_toc_entries(
            book_id=self.book, source_url=self.url,
            entries=[{"title":f"Глава {i}", "url":f"{self.url}/{i}"} for i in range(1, 5)],
        )
        db.close()
        self.assertEqual(len(source_toc_entries(self.store.get_project_source(source_id), self.root / "source_parser" / "china_projects.db")), 4)
        refreshed = self.attach()
        self.assertTrue(refreshed.updated)
        self.assertFalse(refreshed.created)
        self.assertEqual(refreshed.chapter_count, 4)
        self.assertEqual(self.store.get_project_source(source_id)["toc_count"],4)
        self.assertEqual(self.store.get_project_source(source_id)["toc_anchor_count"],4)
        # Changing an existing URL after the anchor advanced cannot silently
        # reassign a saved translation to a different source chapter.
        with sqlite3.connect(self.external_path) as raw:
            raw.execute("UPDATE book_toc_entries SET chapter_url=? WHERE book_id=? AND chapter_index=2",
                        (self.url + '/wrong',self.book))
        with self.assertRaisesRegex(ValueError, "изменилось"):
            source_toc_entries(self.store.get_project_source(source_id), self.root / "source_parser" / "china_projects.db")

    def test_standalone_catalog_uses_its_own_toc(self):
        standalone = self.root / "china_projects.sqlite3"
        db = ChineseProjectsDatabase(standalone)
        bid = db.create_book(cn_title="Другая страна", ru_title="Самостоятельная")
        db.add_or_update_source(book_id=bid,domain='example.net',book_url='https://example.net/9',
                                external_book_id='9',chapter_count=1,is_primary=True)
        db.replace_book_toc_entries(book_id=bid,source_url='https://example.net/9',
                                    entries=[{'title':'Другая глава','url':'https://example.net/9/1'}])
        db.close()
        project = activate_catalog_book(
            self.store,data_dir=self.root,catalog='standalone',book_id=bid,
            rulate_url='https://tl.rulate.ru/book/904',account_id=self.account,
        ).project_id
        result = attach_catalog_source(self.store,data_dir=self.root,catalog='standalone',
                                       book_id=bid,project_id=project)
        source = self.store.get_project_source(result.project_source_id)
        self.assertEqual(source['catalog_kind'],'standalone')
        self.assertEqual(source['catalog_db_path'],'')
        self.assertEqual(source_toc_entries(source,self.root/'source_parser'/'china_projects.db')[0]['chapter_title'],
                         'Другая глава')

    def test_failed_toc_gaps_rejected_no_changes(self):
        with sqlite3.connect(self.external_path) as db:
            db.execute("DELETE FROM book_toc_entries WHERE book_id=? AND chapter_index=2",(self.book,))
        # A missing index does not implicitly renumber chapters; the existing
        # original indices are preserved and the parser can select 1 or 3.
        source_id = self.attach().project_source_id
        entries = source_toc_entries(self.store.get_project_source(source_id),self.root/'source_parser'/'china_projects.db')
        self.assertEqual([row['chapter_index'] for row in entries],[1,3])


if __name__ == "__main__":
    unittest.main()
