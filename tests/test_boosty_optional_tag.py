"""A bad optional Boosty tag must not prevent a complete book part from publishing."""
from __future__ import annotations

from datetime import datetime

import pytest

from full_cycle_app.boosty.browser import (
    BOOSTY_TAG_INPUT_SELECTOR,
    BoostyDomError,
    BoostyPublishResult,
    BoostyWebClient,
)


class FakeTagField:
    def __init__(self, *, maxlength="40", value=""):
        self.maxlength = maxlength
        self.value = value
        self.writes = []

    def input_value(self, **_kwargs):
        return self.value

    def inner_text(self, **_kwargs):
        return self.value

    def fill(self, text, **_kwargs):
        self.value = text
        self.writes.append(text)

    def get_attribute(self, name):
        return self.maxlength if name == "maxlength" else None

    def press(self, key, **_kwargs):
        assert key == "Enter"
        self.value = ""  # browser accepted a tag chip

    def locator(self, _selector):
        return self

    def count(self):
        return 0  # section lookup falls back to checking empty input


class FakePage:
    def wait_for_timeout(self, _value):
        pass


def test_tag_longer_than_boosty_limit_is_truncated_even_if_attribute_larger(monkeypatch):
    from full_cycle_app.boosty import browser

    monkeypatch.setattr(browser.time, "sleep", lambda _x: None)
    messages = []
    client = BoostyWebClient(FakePage(), creator_slug="ranobemen", status=messages.append)
    field = FakeTagField(maxlength="200")
    client._locate_tag_input = lambda **_kw: field

    tag = client.set_tag("Очень длинное название книги " * 5)
    assert len(tag) == 40
    assert field.writes == [tag]
    assert any("только для тега" in msg for msg in messages)


@pytest.mark.parametrize("tag_error", [
    "Boosty не принял текст тега полностью",
    "Boosty не подтвердил добавление тега",
    "Не найдено поле тегов Boosty",
])
def test_optional_tag_failure_keeps_full_post_and_submits_without_tag(tag_error):
    messages = []
    client = BoostyWebClient(FakePage(), creator_slug="ranobemen", status=messages.append)
    calls = []
    tag_field = FakeTagField(value="Непринятый тег")
    client._locate_tag_input = lambda **_kw: tag_field

    client.open_new_post = lambda **_kw: calls.append(("open", None))
    client.set_title = lambda text: calls.append(("title", text))
    client.set_body = lambda text: calls.append(("body", text))

    def rejected(_value):
        client._last_tag_input = tag_field
        raise BoostyDomError(tag_error)

    client.set_tag = rejected
    client.set_access_mode = lambda value: calls.append(("access", value))
    client.set_schedule = lambda _value: True
    client.validate_form = lambda **kwargs: calls.append(("validate", kwargs))
    client.publish = lambda **kwargs: (calls.append(("publish", kwargs)) or BoostyPublishResult(
        remote_url="https://boosty.to/ranobemen/posts/test-id", scheduled=True
    ))

    full_title = "Название всей книги без сокращений, включая номер части(12)"
    full_text = "Оригинальный полный текст главы, который нельзя терять " * 100
    result = client.publish_post(
        title=full_title, body=full_text, tag_name=full_title,
        access_mode="public", level_name=None, scheduled_at=datetime(2031, 1, 1, 18),
    )

    assert result.scheduled
    assert ("title", full_title) in calls
    assert ("body", full_text) in calls
    assert ("access", "public") in calls
    assert next(arg for kind, arg in calls if kind == "validate")["tag_name"] is None
    assert any(kind == "publish" for kind, _arg in calls if isinstance(kind, str))
    assert tag_field.value == ""  # leave no uncommitted invalid text in the form
    assert any("публикации без тега" in msg for msg in messages)


def test_optional_tag_missing_field_skips_without_blocking():
    messages = []
    client = BoostyWebClient(FakePage(), creator_slug="ranobemen", status=messages.append)
    client._locate_tag_input = lambda **_kw: (_ for _ in ()).throw(BoostyDomError("Нет поля тегов"))
    assert client.set_optional_tag("Книга") is None
    assert any("пропущен" in message for message in messages)


def test_optional_tag_does_not_repeatedly_search_for_chip_after_commit():
    client = BoostyWebClient(FakePage(), creator_slug="ranobemen")
    client.set_tag = lambda _name: "Укороченное название"
    client._tag_exists = lambda _name: (_ for _ in ()).throw(AssertionError("second scan"))
    assert client.set_optional_tag("Полное название") == "Укороченное название"


def test_validate_form_does_not_reject_post_for_missing_tag():
    messages = []

    class TitleField:
        first = None

        def __init__(self):
            self.first = self

        def input_value(self):
            return "Полный заголовок(12)"

    class FormPage:
        def locator(self, selector):
            assert selector != BOOSTY_TAG_INPUT_SELECTOR
            return TitleField()

    client = BoostyWebClient(FormPage(), creator_slug="ranobemen", status=messages.append)
    client._editor_text = lambda: "Текст полностью"
    client._tag_exists = lambda _value: (_ for _ in ()).throw(AssertionError("second scan"))
    client.validate_form(title="Полный заголовок(12)", body="Текст полностью", tag_name="короткий")


def test_validate_form_still_blocks_corrupted_title():
    class WrongTitlePage:
        def locator(self, _selector):
            return self

        @property
        def first(self):
            return self

        def input_value(self):
            return "Чужой заголовок"

    client = BoostyWebClient(WrongTitlePage(), creator_slug="ranobemen")
    with pytest.raises(BoostyDomError, match="Заголовок изменился"):
        client.validate_form(title="Верный заголовок", body="Пост")
