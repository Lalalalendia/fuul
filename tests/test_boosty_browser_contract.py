from __future__ import annotations

from datetime import datetime

from full_cycle_app.boosty.browser import (
    BOOSTY_ACCESS_ROOT_SELECTOR,
    BOOSTY_DATE_ROOT_SELECTOR,
    BOOSTY_EDITOR_JS_SELECTOR,
    BOOSTY_EDITOR_ROOT_SELECTOR,
    BOOSTY_LEVEL_ROOT_SELECTOR,
    BOOSTY_PUBLISH_BUTTON_SELECTOR,
    BOOSTY_TITLE_SELECTOR,
    BOOSTY_TAG_INPUT_SELECTOR,
    boosty_browser_owner_id,
    boosty_tag_from_post_title,
    parse_subscription_level_text,
    russian_calendar_day_pattern,
)


def test_boosty_live_form_selectors_use_observed_data_test_ids():
    assert BOOSTY_TITLE_SELECTOR == '[data-test-id="TITLE"]'
    assert BOOSTY_EDITOR_ROOT_SELECTOR == '[data-test-id="RICHEDITOR:ROOT"]'
    assert BOOSTY_EDITOR_JS_SELECTOR == '[data-test-id="RICHEDITOR:EDITOR_JS"]'
    assert BOOSTY_ACCESS_ROOT_SELECTOR == '[data-test-id="ACCESSLEVELS:root"]'
    assert BOOSTY_LEVEL_ROOT_SELECTOR == '[data-test-id="SUBSCRIPTIONLEVELSSELECT:root"]'
    assert BOOSTY_PUBLISH_BUTTON_SELECTOR == '[data-test-id="COMMON_BLOGPOST_BLOGPOSTFORM:PUBLISH_BUTTON"]'
    assert BOOSTY_DATE_ROOT_SELECTOR == '[data-test-id="COMMON_DATENOWORDEFERREDSELECTOR:ROOT"]'
    assert BOOSTY_TAG_INPUT_SELECTOR == 'input[placeholder*="Введите теги"]'


def test_parse_subscription_level_text_from_boosty_dropdown():
    assert parse_subscription_level_text("Мистическая Сфера\nот 700 ₽ и выше") == (
        "Мистическая Сфера",
        "от 700 ₽ и выше",
    )
    assert parse_subscription_level_text("Таинственный Бог\nот 800 ₽ +") == (
        "Таинственный Бог",
        "от 800 ₽ +",
    )
    assert parse_subscription_level_text("без цены") is None


def test_russian_calendar_accessible_day_name_matches_boosty():
    pattern = russian_calendar_day_pattern(datetime(2026, 9, 2, 18, 0))
    assert pattern.search("2 сентября 2026 г.")
    assert pattern.search("2 сентября 2026")
    assert not pattern.search("3 сентября 2026 г.")


def test_boosty_browser_owner_id_is_namespaced_from_rulate_ids():
    assert boosty_browser_owner_id(1) == 20_000_001
    assert boosty_browser_owner_id(123) == 20_000_123


def test_boosty_tag_uses_book_title_without_part_suffix():
    assert boosty_tag_from_post_title("Марвел: Моя мутантская сила — Искра(21)") == "Марвел: Моя мутантская сила — Искра"
    assert boosty_tag_from_post_title("Book (special)(7)") == "Book (special)"
