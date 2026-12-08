"""Structure-aware Rulate collector: both editor states can be correct."""
from __future__ import annotations

import pytest

from full_cycle_app.rulate.chapter_fetch import ReimportChapterFetchFlow
from full_cycle_app.rulate.chapter_structure import (
    ensure_html_paragraph_breaks, inspect_chapter_html, same_chapter_text,
)


PARAGRAPHS = [
    f"Это самостоятельный абзац номер {index}. Здесь идёт продолжение главы "
    f"и герои обсуждают события после сражения {index}. "
    "Необходимо сохранить точные слова и их порядок."
    for index in range(35)
]
GOOD = "".join(f"<p>{para}</p>" for para in PARAGRAPHS)
BAD = "<p>" + " ".join(PARAGRAPHS) + "</p>"


class FakePage:
    def __init__(self, mode: str):
        self.mode = mode


class FakeFlow(ReimportChapterFetchFlow):
    def __init__(self, html_by_mode, *, initial: str, source: str = ""):
        self.messages = []
        super().__init__(log_fn=self.messages.append, check_stop=lambda: None)
        self.html_by_mode = html_by_mode
        self.source = source
        self.toggles = []
        self.page = FakePage(initial)
        self.source_calls = 0

    def _read_chapter_as_displayed(self, page):
        return self.html_by_mode[page.mode]

    def _current_editor_mode(self, page):
        return page.mode

    def _toggle_editor_and_reload(self, page, *, from_mode):
        assert page.mode == from_mode
        self.toggles.append(from_mode)
        page.mode = "disabled" if from_mode == "enabled" else "enabled"

    def _read_ckeditor_source_if_possible(self, page):
        self.source_calls += 1
        return self.source


@pytest.mark.parametrize("mode", ["enabled", "disabled"])
def test_correct_paragraphs_never_toggle_editor(mode):
    flow = FakeFlow({mode: GOOD}, initial=mode)
    assert flow.collect_current_chapter(flow.page) == GOOD
    assert flow.toggles == []
    assert flow.source_calls == 0


@pytest.mark.parametrize("initial", ["enabled", "disabled"])
def test_suspect_paragraphs_flip_whichever_mode_is_current(initial):
    alternate = "disabled" if initial == "enabled" else "enabled"
    flow = FakeFlow({initial: BAD, alternate: GOOD}, initial=initial)
    assert flow.collect_current_chapter(flow.page) == GOOD
    assert flow.toggles == [initial]
    assert flow.source_calls == 0


def test_same_visible_words_different_markup_is_a_safe_improvement():
    a, b = inspect_chapter_html(BAD), inspect_chapter_html(GOOD)
    assert a.suspicious
    assert not b.suspicious
    assert same_chapter_text(a, b)
    assert b.paragraph_count == 35


def test_different_chapter_words_are_not_automatically_selected():
    modified = GOOD.replace("самостоятельный абзац номер 12", "самостоятельный абзац номер 17")
    flow = FakeFlow({"enabled": BAD, "disabled": modified}, initial="enabled")
    with pytest.raises(RuntimeError, match="изменился текст"):
        flow.collect_current_chapter(flow.page)


def test_ckeditor_source_can_recover_both_broken_modes():
    flow = FakeFlow({"enabled": BAD, "disabled": BAD}, initial="enabled", source=GOOD)
    assert flow.collect_current_chapter(flow.page) == GOOD
    assert flow.source_calls == 1


def test_both_modes_bad_without_recovery_stays_retryable():
    flow = FakeFlow({"enabled": BAD, "disabled": BAD}, initial="disabled", source=BAD)
    with pytest.raises(RuntimeError, match="слитные абзацы"):
        flow.collect_current_chapter(flow.page)
    assert flow.source_calls == 1


def test_actual_break_tags_and_div_blocks_count_as_paragraphs():
    html = "<div>Вступление</div><p>Первый абзац<br>Второй абзац</p><div>Последний</div>"
    result = inspect_chapter_html(html)
    assert result.paragraph_count == 4
    assert result.paragraphs == ("Вступление", "Первый абзац", "Второй абзац", "Последний")


def test_short_single_paragraph_is_not_automatically_broken():
    value = "<p>Небольшая авторская заметка.</p>"
    flow = FakeFlow({"disabled": value}, initial="disabled")
    assert flow.collect_current_chapter(flow.page) == value
    assert flow.toggles == []


def test_suspect_long_run_even_when_other_short_paragraphs_exist():
    value = "<p>Короткий ввод.</p><p>" + ("Большой текст. " * 300) + "</p><p>Конец.</p>"
    assert inspect_chapter_html(value).suspicious


def test_plain_newlines_are_made_visible_in_html_preview():
    body = "Привет, читатель.\nЭто отдельная реплика.\nКонец главы."
    assert inspect_chapter_html(body).paragraph_count == 3
    assert ensure_html_paragraph_breaks(body) == (
        "Привет, читатель.<br>Это отдельная реплика.<br>Конец главы."
    )


def test_real_html_paragraphs_keep_original_markup():
    value = "<p>Текст с\nвнутренними пробелами.</p><p>Другой.</p>"
    assert ensure_html_paragraph_breaks(value) == value


class ToggleLocator:
    def __init__(self, page, action):
        self.page, self.action = page, action
        self.first = self

    def count(self):
        if self.action == "offEditor":
            return int(self.page.mode == "enabled")
        return int(self.page.mode == "disabled")

    def wait_for(self, **kwargs):
        return None

    def evaluate(self, javascript):
        self.page.pending_mode = (
            "disabled" if self.action == "offEditor" else "enabled"
        )


class DelayedTogglePage:
    def __init__(self):
        self.mode = "enabled"
        self.pending_mode = None
        self.reloads = 0

    def locator(self, selector):
        return ToggleLocator(self, "offEditor" if "offEditor" in selector else "onEditor")

    def wait_for_function(self, *args, **kwargs):
        # Rulate exposes the new setting only after manual page refresh.
        raise TimeoutError("State is not yet reflected in the DOM")

    def reload(self, **kwargs):
        self.reloads += 1
        self.mode = self.pending_mode
        return type("Response", (), {"status": 200})()

    def wait_for_timeout(self, ms):
        pass


def test_toggle_reload_does_not_depend_on_immediate_dom_flip():
    page = DelayedTogglePage()
    flow = ReimportChapterFetchFlow(log_fn=lambda m: None, check_stop=lambda: None)
    flow._toggle_editor_and_reload(page, from_mode="enabled")
    assert page.reloads == 1
    assert page.mode == "disabled"
