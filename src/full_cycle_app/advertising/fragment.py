from __future__ import annotations

from full_cycle_app.common.performance import profiled_page_goto

def _perf_goto(page, url, *args, **kwargs):
    return profiled_page_goto(page, url, *args, operation="publisher.ad_fragment", **kwargs)

import re
import time
from urllib.parse import urljoin

from full_cycle_app.advertising.block import AD_BLOCK_MARKER


def _js_click(locator) -> None:
    # Повторяет existing force/evaluate click для нестабильных Rulate fragment controls.
    try:
        locator.click(timeout=3000, force=True)
        return
    except Exception:
        pass
    locator.evaluate("(el) => el.click()")


def _wait_visible(locator, timeout_ms: int) -> None:
    # Ждёт видимость конкретного existing control перед следующим fragment step.
    locator.wait_for(state="visible", timeout=timeout_ms)


def _fragment_rows(page):
    # Возвращает строки с fragment tools точно по existing selector family.
    return page.locator("tr:has(div.tools a.add), tr:has(div.tools a.xp), tr:has(div.tools a.edit)")


def _last_addable_row(page):
    # Находит последний существующий fragment с кнопкой «Добавить фрагмент».
    rows = _fragment_rows(page)
    count = rows.count()
    for index in range(count - 1, -1, -1):
        row = rows.nth(index)
        if row.locator('a.add[title*="Добавить фрагмент"]').first.count() > 0:
            return row, count
    raise RuntimeError("Не найден последний fragment с кнопкой add")


def _last_content_row(page):
    # Находит последнюю содержательную строку таблицы; используется и для проверки существующей рекламы.
    selectors = [
        "#Tr tr:has(div.text)",
        "table#Tr tr:has(div.text)",
        "table tr:has(div.text)",
        "tr:has(div.text)",
    ]
    for selector in selectors:
        try:
            rows = page.locator(selector)
            count = rows.count()
            if count > 0:
                return rows.nth(count - 1)
        except Exception:
            continue

    # Legacy fallback для только что созданного пустого fragment-а, где div.text ещё может отсутствовать.
    rows = page.locator("table tr")
    candidates = []
    for index in range(rows.count()):
        row = rows.nth(index)
        try:
            left = (row.locator("td.c").first.inner_text(timeout=500) or "").strip()
            right = (row.locator("td.o").first.inner_text(timeout=500) or "").strip()
        except Exception:
            continue
        if left or right:
            candidates.append(index)
    if not candidates:
        raise RuntimeError("Не найдена строка fragment")
    return rows.nth(candidates[-1])


def _last_table_fragment_row(page):
    """Return the real last fragment row, including a newly-created empty one.

    Important: after add -> plus -> save the new fragment does not yet contain
    ``div.text``.  Looking only at content rows therefore points back to the
    chapter translation fragment and makes the ad overwrite it.
    """
    rows = page.locator("table tr")
    count = rows.count()
    if count <= 0:
        raise RuntimeError("Вообще не найдены строки table tr")

    candidates: list[int] = []
    for index in range(count):
        row = rows.nth(index)
        try:
            left = (row.locator("td.c").first.inner_text(timeout=500) or "").strip()
            right = (row.locator("td.o").first.inner_text(timeout=500) or "").strip()
        except Exception:
            continue
        if left or right:
            candidates.append(index)
    if not candidates:
        raise RuntimeError("Не найдены строки фрагментов с содержимым")
    return rows.nth(candidates[-1])


def _goto_last_fragments_page_if_needed(page) -> None:
    # На длинных главах реклама должна проверяться на последней странице fragment-ов, как в старой программе.
    try:
        items = page.locator("div.chic-pages ul.selectable li")
        count = items.count()
        best_num = -1
        best_href = ""
        current_num = -1
        for index in range(count):
            item = items.nth(index)
            try:
                text = (item.inner_text() or "").strip()
            except Exception:
                text = ""
            if not text.isdigit():
                continue
            num = int(text)
            cls = str(item.get_attribute("class") or "")
            href = ""
            try:
                anchor = item.locator("a")
                if anchor.count() > 0:
                    href = str(anchor.first.get_attribute("href") or "").strip()
            except Exception:
                href = ""
            if num > best_num:
                best_num = num
                best_href = href
            if "active" in cls.split():
                current_num = num
        if best_num >= 0:
            if current_num >= best_num and current_num >= 0:
                return
            if best_href and best_href != "#":
                target = urljoin(page.url, best_href)
                if target.rstrip("/") != page.url.rstrip("/"):
                    _perf_goto(page, target, wait_until="domcontentloaded", timeout=30000)
                    page.wait_for_timeout(350)
                return
    except Exception:
        pass

    try:
        href = page.evaluate(
            """() => {
                let bestHref = '';
                let bestNum = -1;
                for (const a of Array.from(document.querySelectorAll('a'))) {
                    const text = (a.textContent || '').trim();
                    if (!/^\\d+$/.test(text)) continue;
                    const rect = a.getBoundingClientRect();
                    if (rect.top < 0 || rect.top > 250) continue;
                    const raw = (a.getAttribute('href') || '').trim();
                    if (!raw || raw === '#') continue;
                    const num = parseInt(text, 10);
                    if (num > bestNum) { bestNum = num; bestHref = raw; }
                }
                return bestHref;
            }"""
        )
        href = str(href or "").strip()
        if href:
            target = urljoin(page.url, href)
            if target.rstrip("/") != page.url.rstrip("/"):
                _perf_goto(page, target, wait_until="domcontentloaded", timeout=30000)
                page.wait_for_timeout(350)
    except Exception:
        return


def _looks_like_ad_block(html_text: str) -> bool:
    # Новые блоки определяются по marker, старые — по проверенной эвристике старой программы.
    raw = str(html_text or "")
    if not raw:
        return False
    # A separate Erolate migration card grid must never be misclassified as
    # an ordinary Rulate advertisement by the legacy table/cover heuristic.
    if ("full_cycle_erolate_move_v1" in raw.casefold()
            or "data-fca-erolate-migration" in raw.casefold()
            or "erolate.org/book/" in raw.casefold()):
        return False
    if AD_BLOCK_MARKER.casefold() in raw.casefold():
        return True
    value = raw.lower().replace(" ", "")
    score = 0
    if "<table" in value:
        score += 2
    book_links = value.count("tl.rulate.ru/book/")
    if book_links >= 2:
        score += 2
    elif book_links >= 1:
        score += 1
    img_links = value.count("tl.rulate.ru/i/book/")
    if img_links >= 2:
        score += 2
    elif img_links >= 1:
        score += 1
    style_hits = sum(
        1
        for token in ("width:59px", "height:87px", "font-size:9px", "text-align:center")
        if token in value
    )
    if style_hits >= 2:
        score += 2
    elif style_hits:
        score += 1
    return score >= 6


def _marked_ad_fragment_row(page):
    """Find a tagged ad in any visible fragment row on the final TOC page.

    A previous manual edit may have inserted a fragment *after* our ad.  Only
    the unique explicit marker is eligible for non-last replacement, avoiding
    the risk of overwriting an actual chapter-translation fragment.
    """
    rows = page.locator("#Tr tr:has(div.text)")
    for index in range(rows.count() - 1, -1, -1):
        row = rows.nth(index)
        try:
            content = row.locator("div.text").first.inner_html(timeout=3000)
        except Exception:
            continue
        if AD_BLOCK_MARKER.casefold() in str(content or "").casefold():
            return row
    return None


def _open_marked_ad_fragment_editor(page) -> None:
    row = _marked_ad_fragment_row(page)
    if row is None:
        raise RuntimeError("Не найден ранее добавленный рекламный фрагмент")
    edit_btn = row.locator('a.edit[title*="Редактировать перевод"]').first
    if edit_btn.count() == 0:
        edit_btn = row.locator("a.edit").first
    if edit_btn.count() == 0:
        raise RuntimeError("Нет кнопки редактирования существующего рекламного фрагмента")
    _js_click(edit_btn)
    _ensure_editor_enabled(page, reopen_last=True, row_getter=_marked_ad_fragment_row)


def _last_fragment_is_ad(page) -> bool:
    try:
        row = _last_content_row(page)
        html_text = row.locator("div.text").first.inner_html(timeout=3000)
    except Exception:
        return False
    return _looks_like_ad_block(html_text)


def _ensure_editor_enabled(page, *, reopen_last: bool, row_getter=None) -> None:
    # При включении editor Rulate перезагружает интерфейс; после этого reacquire последнюю строку.
    if page.locator("input[name='offEditor']").count() > 0:
        return
    on_btn = page.locator("input[name='onEditor']").first
    if on_btn.count() == 0:
        raise RuntimeError("Не удалось включить editor для рекламного fragment")
    handle = on_btn.element_handle()
    _js_click(on_btn)
    try:
        page.wait_for_function("(el) => !el.isConnected", arg=handle, timeout=25000)
    except Exception:
        pass
    page.wait_for_timeout(500)
    if reopen_last:
        getter = row_getter or _last_content_row
        row = getter(page)
        edit_btn = row.locator('a.edit[title*="Редактировать перевод"]').first
        if edit_btn.count() == 0:
            edit_btn = row.locator("a.edit").first
        _wait_visible(edit_btn, 25000)
        _js_click(edit_btn)


def _open_existing_last_fragment_editor(page) -> None:
    row = _last_content_row(page)
    edit_btn = row.locator('a.edit[title*="Редактировать перевод"]').first
    if edit_btn.count() == 0:
        edit_btn = row.locator("a.edit").first
    if edit_btn.count() == 0:
        raise RuntimeError("Не найдена кнопка редактирования рекламного fragment")
    _js_click(edit_btn)
    _ensure_editor_enabled(page, reopen_last=True, row_getter=_last_content_row)


def _visible_source_control(page):
    """Return a *visible* CKEditor Source control after its async toolbar loads.

    ``count()`` alone is not a readiness check: the Rulate fragment editor can
    mount its CKEditor toolbar after the edit/arrow handler has returned.
    """
    selectors = (
        "a.cke_button__source", "button.cke_button__source",
        "span.cke_button__source", "[aria-label='Источник']",
        "[title='Источник']", "[aria-label='Source']", "[title='Source']",
    )
    for selector in selectors:
        try:
            candidates = page.locator(selector)
            for idx in range(min(candidates.count(), 5)):
                candidate = candidates.nth(idx)
                if candidate.is_visible():
                    return candidate
        except Exception:
            continue
    for label in ("Источник", "Source"):
        try:
            candidates = page.get_by_role("button", name=label, exact=True)
            for idx in range(min(candidates.count(), 5)):
                candidate = candidates.nth(idx)
                if candidate.is_visible():
                    return candidate
        except Exception:
            continue
    return None


def _source_textarea(page):
    try:
        fields = page.locator("textarea.cke_source")
        for idx in range(min(fields.count(), 5)):
            item = fields.nth(idx)
            if item.is_visible():
                return item
    except Exception:
        pass
    return None


def _await_source_editor(page, *, timeout_seconds: float = 20.0):
    """Wait for Rulate CKEditor; never paste raw HTML into visual mode."""
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        existing = _source_textarea(page)
        if existing is not None:
            return existing
        button = _visible_source_control(page)
        if button is not None:
            _js_click(button)
            # Once clicked, do not click again (it would toggle source OFF).
            remaining = max(1000, int((deadline - time.monotonic()) * 1000))
            try:
                page.locator("textarea.cke_source:visible").first.wait_for(state="visible", timeout=remaining)
            except Exception:
                pass
            existing = _source_textarea(page)
            if existing is not None:
                return existing
            raise RuntimeError("Нажата кнопка «Источник», но HTML-поле CKEditor не появилось")
        page.wait_for_timeout(180)
    # Report enough to distinguish 'editor not opened' from 'different toolbar'.
    try:
        edit_count = page.locator(".cke, .cke_editor, textarea.cke_source").count()
    except Exception:
        edit_count = -1
    raise RuntimeError(
        "Не удалось дождаться кнопки «Источник» рекламного фрагмента "
        f"за {timeout_seconds:g} с (элементов CKEditor: {edit_count}). "
        "Проверьте, что форма редактирования главы открыта"
    )


def _fill_open_editor(page, text: str) -> None:
    textarea = _await_source_editor(page)
    try:
        textarea.fill(text, timeout=10000)
    except Exception:
        # Locator.evaluate accepts one argument.  The old page.evaluate(...,
        # textarea, text) had an invalid Playwright signature.
        textarea.evaluate(
            """(el, value) => {
                el.value = value;
                el.dispatchEvent(new Event('input', {bubbles: true}));
                el.dispatchEvent(new Event('change', {bubbles: true}));
            }""",
            text,
        )
    submit = page.locator("#sendTranslate").first
    _wait_visible(submit, 10000)
    _js_click(submit)
    page.wait_for_function(
        """() => {
            const ta = document.querySelector('textarea.cke_source');
            const btn = document.querySelector('#sendTranslate');
            return (!ta || ta.offsetParent === null) && (!btn || btn.offsetParent === null);
        }""",
        timeout=20000,
    )


def append_ad_fragment(page, html_text: str, *, ensure_running) -> None:
    # Создаёт следующий fragment existing add→plus→save→arrow→source→sendTranslate flow и вставляет рекламу.
    text = str(html_text or "").strip()
    if not text:
        return
    ensure_running()
    row, old_count = _last_addable_row(page)
    add_btn = row.locator('a.add[title*="Добавить фрагмент"]').first
    try:
        row.hover(timeout=3000)
        page.wait_for_timeout(250)
    except Exception:
        pass
    _js_click(add_btn)
    plus_btn = page.locator("a.xp").filter(has_text=re.compile(r"^\s*$")) .last
    if plus_btn.count() == 0:
        plus_btn = page.locator("a.xp").last
    _wait_visible(plus_btn, 10000)
    _js_click(plus_btn)
    save_btn = page.locator("button").filter(has_text=re.compile(r"^Сохранить$")).last
    _wait_visible(save_btn, 10000)
    _js_click(save_btn)
    page.wait_for_function(
        """(oldCount) => {
            const saveButtons = Array.from(document.querySelectorAll('button'));
            const saveGone = !saveButtons.find(btn => (btn.textContent || '').trim() === 'Сохранить' && btn.offsetParent !== null);
            const toolRows = Array.from(document.querySelectorAll('tr')).filter(tr => tr.querySelector('div.tools a.add, div.tools a.xp, div.tools a.edit'));
            const countIncreased = toolRows.length > oldCount;
            const tableRows = Array.from(document.querySelectorAll('table tr'));
            let lastUsableRow = null;
            for (const tr of tableRows) {
                const left = (tr.querySelector('td.c')?.innerText || '').trim();
                const right = (tr.querySelector('td.o')?.innerText || '').trim();
                if (left || right) lastUsableRow = tr;
            }
            const hasArrow = !!lastUsableRow && !!lastUsableRow.querySelector('a:has(i.icon-arrow-right), a:has(.icon-arrow-right), i.icon-arrow-right, .icon-arrow-right');
            return saveGone && countIncreased && hasArrow;
        }""",
        arg=old_count,
        timeout=20000,
    )
    ensure_running()
    new_row = _last_table_fragment_row(page)
    arrow = new_row.locator("a:has(i.icon-arrow-right), a:has(.icon-arrow-right)").first
    if arrow.count() == 0:
        arrow = new_row.locator("i.icon-arrow-right, .icon-arrow-right").first
    if arrow.count() == 0:
        raise RuntimeError("Не найдена стрелка нового рекламного fragment")
    _js_click(arrow)
    _ensure_editor_enabled(page, reopen_last=True, row_getter=_last_table_fragment_row)
    _fill_open_editor(page, text)


def upsert_ad_fragment(page, html_text: str, *, ensure_running) -> str:
    # Старый FragmentAddWorker: replace последнего ad fragment, иначе create. Возвращает выполненное действие.
    text = str(html_text or "").strip()
    if not text:
        raise ValueError("Пустой рекламный HTML")
    ensure_running()
    _goto_last_fragments_page_if_needed(page)
    ensure_running()
    if _last_fragment_is_ad(page):
        _open_existing_last_fragment_editor(page)
        _fill_open_editor(page, text)
        return "replace"
    # Replace our previously inserted ad even if another fragment was appended
    # after it.  Do not mistake other non-last HTML tables for our advertising.
    if _marked_ad_fragment_row(page) is not None:
        _open_marked_ad_fragment_editor(page)
        _fill_open_editor(page, text)
        return "replace"
    append_ad_fragment(page, text, ensure_running=ensure_running)
    return "create"
