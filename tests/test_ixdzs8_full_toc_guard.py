from full_cycle_app.sources.parsers.ixdzs8 import expand_ixdzs8_catalog


class _Locator:
    def __init__(self, page, kind: str):
        # Хранит тип fake locator для partial catalog/button сценария.
        self.page = page
        self.kind = kind
        self.first = self

    def count(self) -> int:
        # Возвращает видимый catalog, toggle или текущее число chapter links.
        if self.kind in {"catalog", "toggle"}:
            return 1
        return self.page.chapter_count

    def is_visible(self) -> bool:
        # Эмулирует важный production case: сокращённый #a-list уже видим.
        return True

    def click(self, **_kwargs) -> None:
        # Раскрывает полный каталог после явного клика.
        assert self.kind == "toggle"
        self.page.clicked = True
        self.page.chapter_count = self.page.expected_count


class _VisiblePartialCatalogPage:
    def __init__(self, *, expected_count: int):
        # Создаёт страницу с видимыми восемью последними главами из большого TOC.
        self.expected_count = expected_count
        self.chapter_count = 8
        self.clicked = False

    def locator(self, selector: str):
        # Возвращает разные fake locator по CSS роли.
        if selector == "#a-list":
            return _Locator(self, "catalog")
        if selector == "h2.catalog":
            return _Locator(self, "toggle")
        return _Locator(self, "chapters")

    def get_by_text(self, _pattern, exact: bool = False):
        # Возвращает кнопку «查看完整章节目录» независимо от exact режима.
        return _Locator(self, "toggle")

    def wait_for_timeout(self, _timeout_ms: int) -> None:
        # Не задерживает unit test.
        return None


def test_visible_partial_ixdzs_catalog_is_expanded_until_expected_count() -> None:
    # Проверяет баг: видимый сокращённый список нельзя принимать за полный TOC.
    page = _VisiblePartialCatalogPage(expected_count=457)

    result = expand_ixdzs8_catalog(page, book_id=539129, expected_count=457, timeout_sec=5)

    assert page.clicked is True
    assert result == 457
