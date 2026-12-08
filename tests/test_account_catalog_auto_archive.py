from full_cycle_app.rulate.account_books import AccountCatalogPageReader, account_catalog_is_complete
from full_cycle_app.storage.store import ProjectStore


def book(book_id):
    return {
        'book_id_site': book_id,
        'book_name': f'Книга {book_id}',
        'book_url': f'https://tl.rulate.ru/book/{book_id}',
    }


def test_verified_account_catalog_archives_missing_projects_but_keeps_data_and_other_account(tmp_path):
    store = ProjectStore(tmp_path / 'projects.sqlite3')
    try:
        a = store.add_account(login='a', site_user_id=101)
        b = store.add_account(login='b', site_user_id=202)
        present = store.add_project(rulate_book_id=101, rulate_url='https://tl.rulate.ru/book/101', title_ru='Здесь', account_id=a)
        disappeared = store.add_project(rulate_book_id=102, rulate_url='https://tl.rulate.ru/book/102', title_ru='Пропала', account_id=a)
        completed = store.add_project(rulate_book_id=103, rulate_url='https://tl.rulate.ru/book/103', title_ru='Завершена', account_id=a)
        already_archived = store.add_project(rulate_book_id=104, rulate_url='https://tl.rulate.ru/book/104', title_ru='Старая', account_id=a)
        foreign = store.add_project(rulate_book_id=201, rulate_url='https://tl.rulate.ru/book/201', title_ru='Другая', account_id=b)
        store.replace_rulate_chapter_snapshot(disappeared, [
            {'rulate_chapter_id': 5002, 'chapter_number': 1,
             'chapter_title': 'Глава', 'chapter_url': 'https://tl.rulate.ru/book/102/5002'}
        ])
        store.set_project_lifecycle_status(completed, 'completed')
        store.set_project_lifecycle_status(already_archived, 'archive')
        result = store.archive_account_books_missing_from_catalog(a, [book(101)], catalog_complete=True)
        assert result['archived'] == 2
        assert {entry['rulate_book_id'] for entry in result['archived_books']} == {102, 103}
        assert store.get_project(present)['lifecycle_status'] == 'active'
        assert store.get_project(disappeared)['lifecycle_status'] == 'archive'
        assert store.get_project(completed)['lifecycle_status'] == 'archive'
        assert store.get_project(already_archived)['lifecycle_status'] == 'archive'
        assert store.get_project(foreign)['lifecycle_status'] == 'active'
        assert store.get_project(disappeared)['title_ru'] == 'Пропала'
        assert store.get_project(disappeared)['rulate_url'].endswith('/102')
        assert [row['rulate_chapter_id'] for row in store.list_rulate_chapters(disappeared)] == [5002]
        repeat = store.archive_account_books_missing_from_catalog(a, [book(101)], catalog_complete=True)
        assert repeat['archived'] == 0
    finally:
        store.close()


def test_incomplete_empty_invalid_or_duplicated_catalog_never_archives(tmp_path):
    store = ProjectStore(tmp_path / 'projects.sqlite3')
    try:
        a = store.add_account(login='a', site_user_id=101)
        pid = store.add_project(rulate_book_id=102, rulate_url='https://tl.rulate.ru/book/102', title_ru='Keep', account_id=a)
        for books, complete in [([book(101)], False), ([], True), ([book(101), {'book_id_site': 3}], True), ([book(101), book(101)], True)]:
            result = store.archive_account_books_missing_from_catalog(a, books, catalog_complete=complete)
            assert result['archived'] == 0
            assert result['skipped_reason']
            assert store.get_project(pid)['lifecycle_status'] == 'active'
    finally:
        store.close()


def test_mass_missing_guard_prevents_archiving_on_partial_stats(tmp_path):
    store = ProjectStore(tmp_path / 'projects.sqlite3')
    try:
        a = store.add_account(login='a', site_user_id=101)
        for x in range(100, 120):
            store.add_project(rulate_book_id=x, rulate_url=f'https://tl.rulate.ru/book/{x}', title_ru=f'T{x}', account_id=a)
        result = store.archive_account_books_missing_from_catalog(a, [book(100), book(101), book(102)], catalog_complete=True)
        assert result['archived'] == 0
        assert result['missing_count'] == 17
        assert 'Подозрительное' in result['skipped_reason']
        assert sum(row['lifecycle_status'] == 'archive' for row in store.list_projects(a)) == 0
    finally:
        store.close()


def test_catalog_confidence_rejects_login_redirect_pagination_and_general_links():
    args = dict(
        account_user_id=101,
        page_url='https://tl.rulate.ru/users/101/stat',
        selector='a[href^="/book/"][href$="/stat"]',
        raw_count=2,
        books=[book(11), book(12)],
        has_more_pages=False,
        stable_ids=True,
    )
    assert account_catalog_is_complete(**args) == (True, '')
    for change in [
        {'page_url': 'https://tl.rulate.ru/login'},
        {'page_url': 'https://tl.rulate.ru/users/102/stat'},
        {'selector': 'a[href*="/book/"]'},
        {'has_more_pages': True},
        {'has_limited_period': True},
        {'stable_ids': False},
        {'raw_count': 100},
        {'books': []},
    ]:
        modified = dict(args, **change)
        assert account_catalog_is_complete(**modified)[0] is False


class _CatalogTestReader(AccountCatalogPageReader):
    # Only the page-reader logic; no Qt or browser runtime needed.
    def _log(self, message):
        pass
    def _check_running(self):
        pass
    def _prepare_stat_page(self, page):
        pass


class _StablePage:
    def __init__(self, *, page_url='https://tl.rulate.ru/users/101/stat', selector='a[href^="/book/"][href$="/stat"]', paginated=False, limited_period=False):
        self.url = page_url
        self.selector = selector
        self.paginated = paginated
        self.limited_period = limited_period
    def wait_for_timeout(self, ms):
        pass
    def locator(self, selector):
        page = self
        class Locator:
            def count(self):
                return 2 if selector == page.selector else 0
            def nth(self, index):
                class Item:
                    def get_attribute(self, key):
                        return f'/book/{index + 11}/stat'
                    def inner_text(self):
                        return f'Книга {index + 11}'
                return Item()
        return Locator()
    def evaluate(self, script):
        return self.limited_period if 'selected = document.querySelectorAll' in script else self.paginated


def test_account_catalog_reader_stable_full_list_is_authoritative():
    snap = _CatalogTestReader().read_account_catalog_from_page(_StablePage(), site_user_id=101)
    assert snap['catalog_complete'] is True
    assert [book['book_id_site'] for book in snap['books']] == [11,12]
    partial = _CatalogTestReader().read_account_catalog_from_page(_StablePage(paginated=True), site_user_id=101)
    assert partial['catalog_complete'] is False
    limited = _CatalogTestReader().read_account_catalog_from_page(_StablePage(limited_period=True), site_user_id=101)
    assert limited['catalog_complete'] is False
