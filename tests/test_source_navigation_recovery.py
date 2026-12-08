from full_cycle_app.sources.parsers.navigation_recovery import (
    is_navigation_race_error,
    replace_external_page,
)


class FakePage:
    def __init__(self):
        self.closed = False
        self.timeout = None

    def is_closed(self):
        return self.closed

    def close(self, run_before_unload=False):
        self.closed = True

    def set_default_timeout(self, value):
        self.timeout = value


class FakeContext:
    def __init__(self):
        self.created = []

    def new_page(self):
        page = FakePage()
        self.created.append(page)
        return page


class FakeExternal:
    def __init__(self):
        self._ctx = FakeContext()
        self._page = FakePage()

    @property
    def page(self):
        return self._page


def test_navigation_race_detection_does_not_classify_network_errors():
    assert is_navigation_race_error(
        'Page.goto: Navigation to "https://a/" is interrupted by another navigation to "chrome-error://chromewebdata/"'
    )
    assert not is_navigation_race_error("Page.goto: net::ERR_NAME_NOT_RESOLVED")
    assert not is_navigation_race_error("Page.goto: net::ERR_CONNECTION_REFUSED")


def test_replace_external_page_keeps_context_and_swaps_only_tab():
    ext = FakeExternal()
    old = ext.page
    context = ext._ctx

    new = replace_external_page(ext)

    assert ext._ctx is context
    assert old.closed is True
    assert ext.page is new
    assert new.timeout == 60_000
    assert len(context.created) == 1
