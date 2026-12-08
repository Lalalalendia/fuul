"""Boosty title length handling: never lose `(part)` on a truncated input."""
from __future__ import annotations

from datetime import datetime

import pytest

from full_cycle_app.boosty.browser import (
    BOOSTY_TITLE_SELECTOR,
    BoostyDomError,
    BoostyPublishResult,
    BoostyWebClient,
    _utf16_prefix,
    _utf16_units,
    boosty_title_for_limit,
)


class TitleInput:
    def __init__(self, *, maximum=None, expose_limit=True, rewrite=None):
        self.maximum = maximum
        self.expose_limit = expose_limit
        self.rewrite = rewrite
        self.value = ""
        self.writes = []

    @property
    def first(self):
        return self

    def wait_for(self, **kwargs):
        assert kwargs["state"] == "visible"

    def get_attribute(self, name):
        assert name == "maxlength"
        return str(self.maximum) if self.expose_limit and self.maximum is not None else None

    def evaluate(self, _js):
        return self.maximum if self.expose_limit and self.maximum is not None else -1

    def fill(self, text):
        self.writes.append(text)
        value = text
        if self.maximum is not None:
            value = _utf16_prefix(value, self.maximum)
        if self.rewrite:
            value = self.rewrite(value)
        self.value = value

    def input_value(self, **_kw):
        return self.value


class TitlePage:
    def __init__(self, field):
        self.field = field

    def locator(self, selector):
        assert selector == BOOSTY_TITLE_SELECTOR
        return self.field

    def wait_for_timeout(self, _ms):
        pass


def test_already_short_title_is_unchanged_and_number_survives():
    client = BoostyWebClient(TitlePage(TitleInput(maximum=80)), creator_slug="author")
    assert client.set_title("Книга(125)") == "Книга(125)"
    assert client.page.field.writes == ["Книга(125)"]


def test_declared_dom_limit_truncates_book_only_and_preserves_part_suffix():
    messages, events = [], []
    field = TitleInput(maximum=35)
    client = BoostyWebClient(
        TitlePage(field), creator_slug="author", status=messages.append,
        trace=lambda event, details: events.append((event, details)),
    )
    original = "POV статиста: Моя одержимая невеста злодейка финальный босс игры(127)"
    actual = client.set_title(original)
    assert actual.endswith("(127)")
    assert "…" in actual
    assert _utf16_units(actual) <= 35
    assert field.writes == [actual]  # No first attempt with an invalid full title
    assert any("номер части сохранён" in msg for msg in messages)
    assert any(stage == "title_shortened" for stage, _ in events)


def test_implicit_limit_inferred_only_after_boosty_prefix_truncation():
    field = TitleInput(maximum=27, expose_limit=False)
    client = BoostyWebClient(TitlePage(field), creator_slug="author")
    original = "Очень длинное название книги со многими словами и сюжетными подробностями(28)"
    result = client.set_title(original)
    assert field.writes[0] == original
    assert len(field.writes) == 2
    assert field.writes[-1] == result
    assert result.endswith("(28)")
    assert _utf16_units(result) <= 27
    assert field.value == result


def test_wrong_rewrite_is_not_assumed_to_be_length_limit():
    field = TitleInput(maximum=None, rewrite=lambda text: text.replace(" ", ""))
    client = BoostyWebClient(TitlePage(field), creator_slug="author")
    with pytest.raises(BoostyDomError, match="изменил заголовок не как"):
        client.set_title("Название с пробелом(3)")
    assert len(field.writes) == 1


def test_impossible_limit_refuses_to_publish_without_losing_number():
    with pytest.raises(BoostyDomError, match="не вмещает номер части"):
        boosty_title_for_limit("Название книги(123456789)", 9)


def test_unicode_emoji_uses_browser_utf16_units_and_keeps_complete_emoji():
    original = "🌟" * 24 + " Фантастическая сага(99)"
    shortened = boosty_title_for_limit(original, 22)
    assert shortened.endswith("(99)")
    assert _utf16_units(shortened) <= 22
    assert "\ufffd" not in shortened
    assert "\ud83c" not in shortened


def test_title_without_part_keeps_last_char_marker_when_truncated():
    result = boosty_title_for_limit("Длинный незапланированный заголовок", 14)
    assert result.endswith("…")
    assert _utf16_units(result) <= 14


def test_publishing_confirms_shortened_title_not_original_title():
    original = "Большое длинное название с вторым очень длинным дополнением(456)"
    expected = boosty_title_for_limit(original, 26)
    client = BoostyWebClient(object(), creator_slug="author")
    calls = []

    client.open_new_post = lambda **_kw: calls.append("open")
    client.set_title = lambda value: expected
    client.set_access_mode = lambda _mode: None
    client.set_optional_tag = lambda _tag: None
    client.set_schedule = lambda _date: True
    client.set_body = lambda _text: None
    client.validate_form = lambda **kwargs: calls.append(("validate_title", kwargs["title"]))
    client.publish = lambda **kwargs: (calls.append(("confirm_title", kwargs["expected_title"])) or BoostyPublishResult(
        remote_url="https://boosty.to/author/posts/abc", scheduled=True,
    ))

    client.publish_post(
        title=original, body="Текст", tag_name="Название",
        access_mode="public", level_name=None,
        scheduled_at=datetime(2031, 1, 1, 12, 0),
    )
    assert ("validate_title", expected) in calls
    assert ("confirm_title", expected) in calls
    assert ("confirm_title", original) not in calls


def test_next_post_does_not_reuse_previous_shortened_title():
    client = BoostyWebClient(object(), creator_slug="author")
    client.open_new_post = lambda **_kw: None
    client.set_access_mode = lambda _mode: None
    client.set_optional_tag = lambda _tag: None
    client.set_schedule = lambda _date: True
    client.set_body = lambda _text: None
    client.validate_form = lambda **_kwargs: None
    originals = ["Книга с действительно длинным названием(7)", "Вторая книга(8)"]
    client.set_title = lambda value: boosty_title_for_limit(value, 18)
    for original in originals:
        client.prepare_post(
            title=original, body="Текст", tag_name="Книга",
            access_mode="public", level_name=None,
            scheduled_at=datetime(2031, 1, 1, 12, 0),
        )
        assert client._prepared_title == boosty_title_for_limit(original, 18)
