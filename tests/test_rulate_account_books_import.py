from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.rulate.account_books import normalize_account_book_records


def test_account_book_records_use_legacy_normalization_and_dedupe():
    rows = normalize_account_book_records(
        [
            {"href": "/book/205823/stat", "title": "Автор / Первая книга"},
            {"href": "https://tl.rulate.ru/book/205823", "title": "duplicate"},
            {"href": "/book/77/stat?x=1", "title": "Вторая книга"},
            {"href": "/users/1", "title": "not a book"},
        ]
    )
    assert rows == [
        {
            "book_id_site": 205823,
            "book_name": "Первая книга",
            "book_url": "https://tl.rulate.ru/book/205823",
        },
        {
            "book_id_site": 77,
            "book_name": "Вторая книга",
            "book_url": "https://tl.rulate.ru/book/77",
        },
    ]


def test_bulk_account_book_import_is_atomic_and_owner_safe(tmp_path):
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        account_a = store.add_account(login="A", site_user_id=101)
        account_b = store.add_account(login="B", site_user_id=202)
        existing_a = store.add_project(
            rulate_book_id=1,
            rulate_url="https://tl.rulate.ru/book/1",
            title_ru="Existing A",
            account_id=account_a,
        )
        existing_b = store.add_project(
            rulate_book_id=2,
            rulate_url="https://tl.rulate.ru/book/2",
            title_ru="Existing B",
            account_id=account_b,
        )

        result = store.import_account_books(
            account_a,
            [
                {"book_id_site": 1, "book_url": "https://tl.rulate.ru/book/1", "book_name": "Existing A"},
                {"book_id_site": 2, "book_url": "https://tl.rulate.ru/book/2", "book_name": "Foreign"},
                {"book_id_site": 3, "book_url": "https://tl.rulate.ru/book/3", "book_name": "New A"},
                {"book_id_site": 3, "book_url": "https://tl.rulate.ru/book/3", "book_name": "Duplicate row"},
            ],
        )

        assert result["created"] == 1
        assert result["skipped_existing"] == [1]
        assert len(result["conflicts"]) == 1
        assert result["conflicts"][0]["project_id"] == existing_b
        assert result["invalid"] == 1
        imported = store.get_project_by_rulate_id(3)
        assert imported is not None
        assert int(imported["account_id"]) == account_a
        assert imported["title_ru"] == "New A"
        assert store.get_project(existing_a)["title_ru"] == "Existing A"
    finally:
        store.close()
