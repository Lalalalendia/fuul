"""No-destructive-migration acceptance for the new book-first Full Cycle UI."""
from __future__ import annotations

import hashlib
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from full_cycle_app.books.portfolio import (
    _rulate_id,
    load_book_portfolio,
    load_china_book_details,
)
from full_cycle_app.sources.china.repository import ChineseProjectsDatabase
from full_cycle_app.storage.store import ProjectStore


class PortfolioCompatibilityTests(unittest.TestCase):
    def test_no_existing_databases_are_created(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            snapshot = load_book_portfolio(root)
            self.assertEqual(snapshot.books, ())
            self.assertEqual(len(snapshot.warnings), 2)
            self.assertEqual(list(root.iterdir()), [])

    def test_linking_counts_existing_ids_and_read_only_files(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            store = ProjectStore(root / "projects.sqlite3")
            china = ChineseProjectsDatabase(root / "source_parser" / "china_projects.db")
            account_id = store.add_account(login="test_author", site_user_id=251)
            project_id = store.add_project(
                rulate_book_id=150, rulate_url="https://tl.rulate.ru/book/150",
                title_ru="Рабочая книга", account_id=account_id,
            )
            source_book_id = china.create_book(
                cn_title="中国书", ru_title="Наша книга", chapter_count=9,
                rulate_url="https://tl.rulate.ru/book/150", rulate_status="mine",
            )
            china.replace_book_toc_entries(
                book_id=source_book_id, source_url="https://cn.example.org/b/9",
                entries=[{"title": f"Глава {n}", "url": f"https://cn.example.org/b/9/{n}"} for n in range(1, 10)],
            )
            source_id = store.add_or_update_source(
                project_id=project_id, source_book_id=source_book_id,
                source_url="https://cn.example.org/b/9", domain="cn.example.org",
                external_book_id="9", toc_count=9,
            )
            store.save_source_chapters(project_source_id=source_id, chapters=[
                {"chapter_index": 1, "chapter_title": "Глава 1", "source_text": "Исходник один"},
                {"chapter_index": 2, "chapter_title": "Глава 2", "source_text": "Исходник два"},
            ])
            store.save_chapter_translation_edit(
                project_source_id=source_id, chapter_index=1,
                translated_html="<p>Текст</p>", translated_text="Текст",
            )
            foreign_id = china.create_book(cn_title="Другая", rulate_status="taken")
            china.close()
            store.close()

            paths = (root / "projects.sqlite3", root / "source_parser" / "china_projects.db")
            before = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}
            snapshot = load_book_portfolio(root)
            details = load_china_book_details(root, source_book_id)
            after = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in paths}

            self.assertEqual(before, after, "The portfolio must never write original SQLite files")
            self.assertEqual(snapshot.project_count, 1)
            self.assertEqual(snapshot.china_count, 2)
            self.assertEqual(snapshot.linked_count, 1)
            self.assertEqual(len(snapshot.books), 2)
            linked = next(b for b in snapshot.books if b["project_id"] == project_id)
            self.assertEqual(linked["china_book_id"], source_book_id)
            self.assertEqual(linked["origin"], "Обе базы")
            self.assertEqual(linked["account"], "test_author")
            self.assertEqual(linked["toc_count"], 9)
            self.assertEqual(linked["collected"], 2)
            self.assertEqual(linked["translated"], 1)
            self.assertEqual(linked["next_action"], "Перевести главы")
            self.assertTrue(any(b["china_book_id"] == foreign_id and not b["project_id"] for b in snapshot.books))
            self.assertEqual(len(details["toc"]), 9)

    def test_never_merge_similar_titles(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            store = ProjectStore(root / "projects.sqlite3")
            china = ChineseProjectsDatabase(root / "source_parser" / "china_projects.db")
            aid = store.add_account(login="account", site_user_id=252)
            store.add_project(
                rulate_book_id=650, rulate_url="https://tl.rulate.ru/book/650",
                title_ru="Одинаковое название", account_id=aid,
            )
            china.create_book(cn_title="中文", ru_title="Одинаковое название")
            china.close()
            store.close()
            result = load_book_portfolio(root)
            self.assertEqual(result.linked_count, 0)
            self.assertEqual(len(result.books), 2)

    def test_conflicting_links_are_kept_separate_for_review(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            store = ProjectStore(root / "projects.sqlite3")
            china = ChineseProjectsDatabase(root / "source_parser" / "china_projects.db")
            aid = store.add_account(login="account", site_user_id=253)
            pid = store.add_project(
                rulate_book_id=900, rulate_url="https://tl.rulate.ru/book/900",
                title_ru="Книга", account_id=aid,
            )
            first_id = china.create_book(cn_title="Первая", rulate_url="https://tl.rulate.ru/book/900")
            second_id = china.create_book(cn_title="Вторая")
            china.add_or_update_source(
                book_id=second_id, domain="cn.example.org",
                book_url="https://cn.example.org/2", external_book_id="2",
            )
            store.add_or_update_source(
                project_id=pid, source_book_id=second_id,
                source_url="https://cn.example.org/2", domain="cn.example.org",
                external_book_id="2", toc_count=10,
            )
            china.close()
            store.close()
            result = load_book_portfolio(root)
            self.assertEqual(result.linked_count, 0)
            self.assertEqual(len(result.books), 3)
            self.assertTrue(all(b["needs_review"] for b in result.books))
            self.assertEqual({b["china_book_id"] for b in result.books}, {0, first_id, second_id})

    def test_source_link_without_rulate_catalog_url(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            store = ProjectStore(root / "projects.sqlite3")
            china = ChineseProjectsDatabase(root / "source_parser" / "china_projects.db")
            account = store.add_account(login="author", site_user_id=254)
            pid = store.add_project(
                rulate_book_id=901, rulate_url="https://tl.rulate.ru/book/901",
                title_ru="Наша", account_id=account,
            )
            cid = china.create_book(cn_title="作品", ru_title="Наша")
            china.add_or_update_source(
                book_id=cid, domain="cn.example.org",
                book_url="https://cn.example.org/novel/10", external_book_id="10",
            )
            store.add_or_update_source(
                project_id=pid, source_book_id=cid,
                source_url="https://cn.example.org/novel/10", domain="cn.example.org",
                external_book_id="10", toc_count=0,
            )
            china.close()
            store.close()
            snapshot = load_book_portfolio(root)
            self.assertEqual(snapshot.linked_count, 1)
            self.assertEqual(len(snapshot.books), 1)
            self.assertEqual(snapshot.books[0]["china_book_id"], cid)

    def test_reused_numeric_source_id_with_different_url_is_not_linked(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            store = ProjectStore(root / "projects.sqlite3")
            china = ChineseProjectsDatabase(root / "source_parser" / "china_projects.db")
            account = store.add_account(login="author", site_user_id=255)
            pid = store.add_project(
                rulate_book_id=902, rulate_url="https://tl.rulate.ru/book/902",
                title_ru="Наша", account_id=account,
            )
            cid = china.create_book(cn_title="Неверный другой исходник")
            china.add_or_update_source(
                book_id=cid, domain="cn.example.org",
                book_url="https://cn.example.org/wrong", external_book_id="wrong",
            )
            store.add_or_update_source(
                project_id=pid, source_book_id=cid,
                source_url="https://cn.example.org/correct", domain="cn.example.org",
                external_book_id="correct", toc_count=0,
            )
            china.close()
            store.close()
            snapshot = load_book_portfolio(root)
            self.assertEqual(snapshot.linked_count, 0)
            self.assertEqual(len(snapshot.books), 2)
            self.assertTrue(all(book["needs_review"] for book in snapshot.books))

    def test_original_standalone_china_manager_db_is_visible_without_id_collision(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            internal = ChineseProjectsDatabase(root / "source_parser" / "china_projects.db")
            standalone = ChineseProjectsDatabase(root / "china_projects.sqlite3")
            internal_id = internal.create_book(cn_title="Первая")
            standalone_id = standalone.create_book(cn_title="Другая")
            self.assertEqual(internal_id, standalone_id)
            internal.close()
            standalone.close()
            snapshot = load_book_portfolio(root)
            self.assertEqual(snapshot.china_count, 2)
            self.assertEqual(len(snapshot.books), 2)
            self.assertEqual({b["catalog"] for b in snapshot.books}, {"full", "standalone"})
            details = load_china_book_details(root, standalone_id, catalog="standalone")
            self.assertEqual(details["cn_title"], "Другая")

    def test_external_standalone_db_can_be_connected_without_copying(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            outside = root / "other-install" / "data" / "china_projects.sqlite3"
            db = ChineseProjectsDatabase(outside)
            book_id = db.create_book(cn_title="Внешняя книга", ru_title="Книга из другого каталога")
            db.close()
            old_checksum = hashlib.sha256(outside.read_bytes()).hexdigest()
            snapshot = load_book_portfolio(root / "new-install" / "data", external_china_db=outside)
            self.assertEqual(snapshot.china_count, 1)
            self.assertEqual(snapshot.books[0]["catalog"], "external")
            details = load_china_book_details(
                root / "new-install" / "data", book_id,
                catalog="external", external_china_db=outside,
            )
            self.assertEqual(details["ru_title"], "Книга из другого каталога")
            self.assertEqual(hashlib.sha256(outside.read_bytes()).hexdigest(), old_checksum)
            self.assertFalse((root / "new-install" / "data").exists())

    def test_missing_selected_external_database_is_never_created(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            external = root / "missing" / "china_projects.sqlite3"
            snapshot = load_book_portfolio(root, external_china_db=external)
            self.assertFalse(external.exists())
            self.assertTrue(any("Выбранная внешняя БД не найдена" in w for w in snapshot.warnings))

    def test_corrupt_database_fails_closed(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "projects.sqlite3").write_text("not sqlite")
            with self.assertRaises(sqlite3.DatabaseError):
                load_book_portfolio(root)

    def test_url_identity_is_strict(self):
        self.assertEqual(_rulate_id("https://tl.rulate.ru/book/150?x=1"), 150)
        self.assertEqual(_rulate_id("https://bad-rulate.ru/book/150"), 0)
        self.assertEqual(_rulate_id("https://tl.rulate.ru/book/150/chapters"), 0)
        self.assertEqual(_rulate_id("https://tl.rulate.ru/book/not-a-number"), 0)


if __name__ == "__main__":
    unittest.main()
