"""Activation must use legacy files safely, without data loss or silent ID joins."""
from __future__ import annotations

import hashlib
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from full_cycle_app.books.activation import activate_catalog_book
from full_cycle_app.books.portfolio import load_book_portfolio
from full_cycle_app.sources.china.repository import ChineseProjectsDatabase
from full_cycle_app.storage.store import ProjectStore


class BookActivationCompatibilityTests(unittest.TestCase):
    def _create(self, root: Path, kind="full"):
        store = ProjectStore(root / "projects.sqlite3")
        aid = store.add_account(login="owner1", site_user_id=701)
        path = (root / "source_parser" / "china_projects.db") if kind == "full" else (root / "china_projects.sqlite3")
        china = ChineseProjectsDatabase(path)
        bid = china.create_book(cn_title="书名", ru_title="Русское название", chapter_count=7)
        china.add_or_update_source(
            book_id=bid, domain="example.org", book_url="https://example.org/novel/111",
            external_book_id="111", chapter_count=7, is_primary=True,
        )
        china.replace_book_toc_entries(
            book_id=bid, source_url="https://example.org/novel/111",
            entries=[{"title": f"Глава {x}", "url": f"https://example.org/novel/111/{x}"} for x in range(1, 8)],
        )
        china.close()
        return store, aid, bid, path

    def _activate(self, store, root, aid, bid, **kwargs):
        return activate_catalog_book(
            store, data_dir=root, catalog=kwargs.pop("catalog", "full"),
            book_id=bid, rulate_url=kwargs.pop("rulate_url", "https://tl.rulate.ru/book/701"),
            account_id=aid, **kwargs,
        )

    def test_new_full_catalog_book_activates_without_copying_originals(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            store, aid, bid, catalog_path = self._create(root)
            original_hash = hashlib.sha256(catalog_path.read_bytes()).hexdigest()
            result = self._activate(store, root, aid, bid)
            self.assertTrue(result.created_project)
            self.assertTrue(result.catalog_link_created)
            self.assertTrue(result.attached_source)
            self.assertEqual(store.get_project(result.project_id)["account_id"], aid)
            self.assertEqual(store.get_project(result.project_id)["rulate_book_id"], 701)
            sources = store.list_sources(result.project_id)
            self.assertEqual(len(sources), 1)
            self.assertEqual(sources[0]["source_book_id"], bid)
            self.assertEqual(sources[0]["source_url"], "https://example.org/novel/111")
            self.assertTrue(Path(result.backup_path).is_file())
            with sqlite3.connect(result.backup_path) as backup:
                self.assertEqual(backup.execute("SELECT COUNT(*) FROM projects").fetchone()[0], 0)
            self.assertEqual(hashlib.sha256(catalog_path.read_bytes()).hexdigest(), original_hash)
            snap = load_book_portfolio(root)
            self.assertEqual(snap.linked_count, 1)
            self.assertEqual(len(snap.books), 1)
            self.assertEqual(snap.books[0]["project_id"], result.project_id)
            store.close()

    def test_existing_translated_project_is_not_recreated_or_rewritten(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            store, aid, bid, _ = self._create(root)
            pid = store.add_project(
                rulate_book_id=701, rulate_url="https://tl.rulate.ru/book/701",
                title_ru="Рабочая книга", account_id=aid,
            )
            sid = store.add_or_update_source(
                project_id=pid, source_book_id=bid, source_url="https://example.org/novel/111",
                domain="example.org", external_book_id="111", toc_count=7,
            )
            store.save_source_chapters(project_source_id=sid, chapters=[
                {"chapter_index": 1, "chapter_title": "Глава 1", "source_text": "Исходник"},
            ])
            store.save_chapter_translation_edit(
                project_source_id=sid, chapter_index=1,
                translated_html="<p>Перевод</p>", translated_text="Перевод",
            )
            result = self._activate(store, root, aid, bid)
            self.assertFalse(result.created_project)
            self.assertFalse(result.attached_source)
            self.assertEqual(result.project_id, pid)
            twice = self._activate(store, root, aid, bid)
            self.assertFalse(twice.created_project)
            self.assertFalse(twice.catalog_link_created)
            self.assertEqual(twice.project_id, pid)
            self.assertEqual(len(store.list_sources(pid)), 1)
            with store._read_connection() as conn:
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0], 1)
                self.assertEqual(conn.execute("SELECT COUNT(*) FROM book_catalog_links").fetchone()[0], 1)
                self.assertEqual(conn.execute(
                    "SELECT translated_text FROM source_chapters WHERE project_source_id=? AND chapter_index=1", (sid,)
                ).fetchone()[0], "Перевод")
            store.close()

    def test_standalone_catalog_same_numeric_id_does_not_attach_wrong_source(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            store, aid, bid, path = self._create(root, kind="standalone")
            internal = ChineseProjectsDatabase(root / "source_parser" / "china_projects.db")
            other_id = internal.create_book(cn_title="Другая книга")
            self.assertEqual(bid, other_id)
            internal.close()
            before = hashlib.sha256(path.read_bytes()).hexdigest()
            result = self._activate(store, root, aid, bid, catalog="standalone")
            self.assertTrue(result.created_project)
            self.assertFalse(result.attached_source)
            self.assertEqual(store.list_sources(result.project_id), [])
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)
            snapshot = load_book_portfolio(root)
            self.assertEqual(snapshot.linked_count, 1)
            self.assertEqual(len(snapshot.books), 2)
            project_row = next(b for b in snapshot.books if b["project_id"])
            self.assertEqual(project_row["catalog"], "standalone")
            store.close()

    def test_external_database_link_is_scoped_to_exact_file(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            outside = root / "outside" / "china_projects.sqlite3"
            china = ChineseProjectsDatabase(outside)
            bid = china.create_book(cn_title="Другой каталог", ru_title="Новая книга")
            china.close()
            store = ProjectStore(root / "projects.sqlite3")
            aid = store.add_account(login="owner", site_user_id=702)
            result = self._activate(
                store, root, aid, bid, catalog="external", external_china_db=outside,
            )
            snapshot = load_book_portfolio(root, external_china_db=outside)
            self.assertEqual(snapshot.linked_count, 1)
            self.assertEqual(snapshot.books[0]["project_id"], result.project_id)
            absent = load_book_portfolio(root)
            self.assertEqual(absent.linked_count, 0)
            self.assertTrue(absent.books[0]["needs_review"])
            self.assertEqual(store.list_sources(result.project_id), [])
            store.close()

    def test_mismatched_account_existing_project_rejected(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            store, aid, bid, _ = self._create(root)
            second = store.add_account(login="owner2", site_user_id=702)
            pid = store.add_project(
                rulate_book_id=701, rulate_url="https://tl.rulate.ru/book/701", title_ru="Старая", account_id=second,
            )
            with self.assertRaisesRegex(ValueError, "другому аккаунту"):
                self._activate(store, root, aid, bid)
            self.assertIsNotNone(store.get_project(pid))
            with store._read_connection() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM book_catalog_links").fetchone()[0], 0)
            store.close()

    def test_invalid_or_conflicting_rulate_reference_is_rejected_without_write(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            store, aid, bid, path = self._create(root)
            with sqlite3.connect(path) as db:
                db.execute("UPDATE books SET rulate_url='https://tl.rulate.ru/book/12' WHERE id=?", (bid,))
            with self.assertRaisesRegex(ValueError, "отличается"):
                self._activate(store, root, aid, bid)
            with self.assertRaisesRegex(ValueError, "точную ссылку"):
                self._activate(store, root, aid, bid, rulate_url="https://evil.com/book/701")
            with sqlite3.connect(path) as db:
                db.execute("UPDATE books SET rulate_status='taken' WHERE id=?", (bid,))
            with self.assertRaisesRegex(ValueError, "чужая"):
                self._activate(store, root, aid, bid)
            with store._read_connection() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM projects").fetchone()[0], 0)
            store.close()

    def test_catalog_replacement_is_detected_not_silently_joined(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            store, aid, bid, path = self._create(root)
            self._activate(store, root, aid, bid)
            with sqlite3.connect(path) as db:
                db.execute("UPDATE books SET cn_title='Чужая книга' WHERE id=?", (bid,))
            snapshot = load_book_portfolio(root)
            self.assertEqual(snapshot.linked_count, 0)
            self.assertTrue(any(b["needs_review"] for b in snapshot.books))
            with self.assertRaisesRegex(ValueError, "Каталог изменён"):
                self._activate(store, root, aid, bid)
            store.close()

    def test_conflicting_existing_source_rolls_back_all_writes(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            store, aid, bid, _ = self._create(root)
            pid = store.add_project(
                rulate_book_id=701, rulate_url="https://tl.rulate.ru/book/701", title_ru="Existing", account_id=aid,
            )
            sid = store.add_or_update_source(
                project_id=pid, source_book_id=bid + 40,
                source_url="https://example.org/novel/111", domain="example.org",
                external_book_id="111", toc_count=7,
            )
            with self.assertRaisesRegex(ValueError, "другой ID"):
                self._activate(store, root, aid, bid)
            with store._read_connection() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM book_catalog_links").fetchone()[0], 0)
                self.assertEqual(db.execute("SELECT source_book_id FROM project_sources WHERE id=?", (sid,)).fetchone()[0], bid+40)
            store.close()

    def test_one_rulate_book_cannot_become_two_projects(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            store, aid, bid, _ = self._create(root)
            result = self._activate(store, root, aid, bid)
            china = ChineseProjectsDatabase(root / "source_parser" / "china_projects.db")
            second_book = china.create_book(cn_title="Вторая")
            china.close()
            with self.assertRaisesRegex(ValueError, "другой книгой"):
                self._activate(store, root, aid, second_book)
            with store._read_connection() as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM projects").fetchone()[0], 1)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM book_catalog_links").fetchone()[0], 1)
            self.assertEqual(store.get_project(result.project_id)["rulate_book_id"], 701)
            store.close()


if __name__ == "__main__":
    unittest.main()
