"""Regression checks for the statistics-table-first account collector."""

from full_cycle_app.rulate.account_books import AccountCatalogPageReader


class Page:
    url = "https://tl.rulate.ru/users/101/stat"

    def __init__(self, rows):
        self.rows = list(rows)

    def wait_for_selector(self, *args, **kwargs):
        return None

    def wait_for_timeout(self, *args, **kwargs):
        return None

    def evaluate(self, source):
        if "const table = document.querySelector" in source:
            return {"found": True, "rows": self.rows}
        if "selected = document.querySelectorAll" in source:
            return False
        return False

    def locator(self, selector):
        raise AssertionError("When a statistics table exists, do not inspect unrelated page links")


class Reader(AccountCatalogPageReader):
    def _check_running(self):
        return None

    def _log(self, message):
        return None

    def _prepare_stat_page(self, page):
        return None


def test_account_stats_table_is_authoritative_for_mixed_book_navigation():
    page = Page([
        {"href": "/book/111", "title": "Global Lord / Глобальный Лорд"},
        {"href": "/book/222", "title": "Discount Cashback / Система кэшбэка"},
        {"href": "/book/333", "title": "Magic Throne / Магический трон"},
    ])
    result = Reader().read_account_catalog_from_page(page, site_user_id=101)
    assert result["catalog_complete"] is True
    assert result["table_rows"] == 3
    assert result["book_links"] == 3
    assert [row["book_id_site"] for row in result["books"]] == [111, 222, 333]
    assert result["books"][0]["book_name"] == "Глобальный Лорд"


def test_stats_table_does_not_accept_unidentified_or_empty_book_rows():
    result = Reader().read_account_catalog_from_page(
        Page([
            {"href": "/book/111", "title": "Первая книга"},
            {"href": "", "title": "Название без ID"},
        ]), site_user_id=101,
    )
    assert result["table_rows"] == 2
    assert result["book_links"] == 1
    assert len(result["books"]) == 1
    assert result["catalog_complete"] is False
    assert "нераспознанных" in result["archive_skip_reason"]
