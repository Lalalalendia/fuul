from __future__ import annotations
from collections.abc import Callable
from typing import TYPE_CHECKING
from full_cycle_app.rulate.chapter_structure import (
    ensure_html_paragraph_breaks, inspect_chapter_html, same_chapter_text,
)
from full_cycle_app.rulate.rate_control import RulateRateLimited
if TYPE_CHECKING:
    from full_cycle_app.rulate.rate_control import RulateAdaptivePacer
class ReimportChapterFetchFlow:
    """Canonical Rulate chapter text collection flow."""
    def __init__(
        self, *, log_fn: Callable[[str], None], check_stop: Callable[[], None],
        rate_pacer: RulateAdaptivePacer | None = None,
    ):
        # Сохраняет только orchestration callbacks; browser/profile/DB остаются владельцами full-cycle приложения.
        self._log_fn = log_fn
        self._check_stop = check_stop
        self._rate_pacer = rate_pacer
    def _log(self, message: str) -> None:
        # Передаёт existing diagnostic line в текущий Rulate sync log.
        self._log_fn(str(message or ""))
    def _before_action_request(self) -> None:
        # Editor controls may perform AJAX calls. Pace those user-authorized
        # operations too, not only page.goto and explicit fragment fetches.
        if self._rate_pacer is not None:
            self._rate_pacer.before_request(check_stop=self._check_stop)
    def check_auth_on_page(self, page) -> None:
        # Повторяет existing auth marker: достаточно logout-link или видимой ссылки «Выйти».
        if page.locator("a[href*='logout']").count() > 0:
            return
        if page.locator("a:has-text('Выйти')").count() > 0:
            return
        raise RuntimeError("Профиль не авторизован на сайте (не найдена кнопка выхода)")
    def _scroll_center(self, locator) -> None:
        # Центрирует existing-control перед JavaScript click.
        locator.first.evaluate("(el) => el.scrollIntoView({block:'center', inline:'nearest'})")
    def _ensure_editor_enabled(self, page) -> bool:
        # Включает редактор тем же переключателем, что старый reimport ChapterFetchWorker.
        if page.locator("input[name='offEditor']").count() > 0:
            self._log("✅ Редактор уже включён")
            return False
        self._log("🛠 Включаю редактор...")
        on_btn = page.locator("input[name='onEditor']").first
        on_btn.wait_for(state="visible", timeout=25_000)
        self._scroll_center(on_btn)
        self._before_action_request()
        on_btn.evaluate("(el) => el.click()")
        page.wait_for_function(
            """() => {
                const onEl = document.querySelector("input[name='onEditor']");
                const offEl = document.querySelector("input[name='offEditor']");
                return !onEl || !!offEl;
            }""",
            timeout=25_000,
        )
        self._log("✅ Редактор переключён")
        return True
    def _open_edit(self, page) -> None:
        # Открывает edit со страницы главы и повторяет вход после existing-переключения редактора.
        self._log("✏️ Открываю форму редактирования...")
        edit_btn = page.locator("div.tools > a.edit[title='Редактировать перевод']").first
        if edit_btn.count() == 0:
            edit_btn = page.locator("div.tools > a.edit").first
        edit_btn.wait_for(state="visible", timeout=25_000)
        self._scroll_center(edit_btn)
        self._before_action_request()
        edit_btn.evaluate("(el) => el.click()")
        page.wait_for_timeout(600)
        if page.locator("input[name='onEditor']").count() > 0:
            switched = self._ensure_editor_enabled(page)
            if switched:
                self._log("🔁 Повторно открываю форму после включения редактора...")
                edit_btn = page.locator("div.tools > a.edit[title='Редактировать перевод']").first
                if edit_btn.count() == 0:
                    edit_btn = page.locator("div.tools > a.edit").first
                edit_btn.wait_for(state="visible", timeout=25_000)
                self._scroll_center(edit_btn)
                self._before_action_request()
                edit_btn.evaluate("(el) => el.click()")
                page.wait_for_timeout(800)
    def _count_fragments(self, page) -> int:
        # Считает existing div.text fragments и при DOM-ошибке сохраняет однофрагментный fallback.
        try:
            return int(page.locator("div.text").count())
        except Exception:
            return 1
    def _switch_to_source_mode(self, page) -> None:
        # Переключает CKEditor в existing source mode перебором тех же четырёх controls.
        self._log("🔎 Переключаю CKEditor в режим 'Источник'...")
        candidates = [
            page.locator("a.cke_button__source").first,
            page.locator("span.cke_button__source").first,
            page.locator("a").filter(has_text="Источник").first,
            page.locator("span").filter(has_text="Источник").first,
        ]
        last_error = None
        clicked = False
        for button in candidates:
            try:
                if button.count() == 0:
                    continue
                button.wait_for(state="visible", timeout=5_000)
                self._scroll_center(button)
                button.evaluate("(el) => el.click()")
                clicked = True
                break
            except Exception as exc:
                last_error = exc
        if not clicked:
            raise RuntimeError(f"Не удалось включить режим 'Источник': {last_error}")
        page.wait_for_selector("textarea.cke_source", state="visible", timeout=15_000)
        self._log("✅ Режим 'Источник' открыт")
    def _extract_source_html(self, page) -> str:
        # Собирает innerHTML всех div.text тем же одним evaluate, что existing reimport.
        self._log("📥 Собираю HTML из всех фрагментов главы...")
        html = page.evaluate(
            """
            () => {
                const blocks = document.querySelectorAll("div.text");
                const parts = [];
                for (const b of blocks) {
                    const h = (b.innerHTML || "").trim();
                    if (h.length > 0) parts.push(h);
                }
                return parts.join("\\n\\n");
            }
            """
        )
        text = str(html or "")
        self._log(f"📏 Длина HTML: {len(text)}")
        return text
    def _collect_fragments_fast(self, page) -> str:
        """Fetch extra fragments one-by-one, honoring site pacing and HTTP limits.

        The old JS evaluated one loop of unrestricted `fetch` calls without
        checking status. A 429 HTML/error body could be mistaken for a chapter.
        Browser-side fetch keeps the authorized session while Python owns the
        delay, status inspection and cooperative stop between fragments.
        """
        self._log("Собираю фрагменты главы с общим ограничением запросов")
        initial = page.evaluate(
            r"""() => {
                function extract(doc) {
                    const out = [];
                    for (const b of doc.querySelectorAll('div.text')) {
                        const h = (b.innerHTML || '').trim();
                        if (!h || h.includes('Скачать')) continue;
                        if (h.includes('tl.rulate.ru/book/') && h.includes('<table')) continue;
                        out.push(h);
                    }
                    return out;
                }
                const urls = new Set();
                document.querySelectorAll('div.chic-pages a').forEach(a => {
                    const txt = (a.textContent || '').trim();
                    if (!/^\d+$/.test(txt)) return;
                    try {
                        const u = new URL(a.getAttribute('href'), location.href);
                        if (u.origin === location.origin && u.href !== location.href) urls.add(u.href);
                    } catch (_) {}
                });
                return {fragments: extract(document), urls: [...urls].sort()};
            }"""
        ) or {}
        fragments = list(initial.get("fragments") or [])
        for url in initial.get("urls") or []:
            self._check_stop()
            if self._rate_pacer is not None:
                self._rate_pacer.before_request(check_stop=self._check_stop)
            result = page.evaluate(
                r"""async (url) => {
                    const abort = new AbortController();
                    const timer = setTimeout(() => abort.abort(), 30000);
                    try {
                        const res = await fetch(url, {signal: abort.signal, credentials: 'same-origin'});
                        return {
                            status: res.status,
                            retryAfter: res.headers.get('retry-after'),
                            html: res.ok ? await res.text() : '',
                        };
                    } finally { clearTimeout(timer); }
                }""", url,
            ) or {}
            code = int(result.get("status") or 0)
            if self._rate_pacer is not None:
                self._rate_pacer.observe_http(code, retry_after=result.get("retryAfter"))
            if code < 200 or code >= 300:
                raise RuntimeError(f"Rulate fragment HTTP {code}: {url}")
            pieces = page.evaluate(
                r"""html => {
                    const doc = new DOMParser().parseFromString(html, 'text/html');
                    const out = [];
                    for (const b of doc.querySelectorAll('div.text')) {
                        const h = (b.innerHTML || '').trim();
                        if (!h || h.includes('Скачать')) continue;
                        if (h.includes('tl.rulate.ru/book/') && h.includes('<table')) continue;
                        out.push(h);
                    }
                    return out;
                }""", str(result.get("html") or ""),
            ) or []
            if not pieces:
                raise RuntimeError(f"Rulate не вернул текст дополнительного фрагмента: {url}")
            fragments.extend(pieces)
            self._check_stop()
        text = "\n\n".join(
            item if item.lstrip().lower().startswith(("<p", "<div", "<table", "<h", "<ul", "<ol", "<blockquote"))
            else "<p>" + item.strip() + "</p>"
            for item in fragments if str(item).strip()
        )
        self._log(f"Длина HTML: {len(text)}")
        return text
    def _read_chapter_as_displayed(self, page) -> str:
        # Read before opening CKEditor: edit/source controls can rewrite the DOM.
        fragment_count = self._count_fragments(page)
        self._log(f"🧩 Фрагментов в главе: {fragment_count}")
        if fragment_count <= 1:
            return self._extract_source_html(page)
        return self._collect_fragments_fast(page)

    @staticmethod
    def _current_editor_mode(page) -> str:
        # Toggle name indicates the action available, not which layout is correct.
        enabled = page.locator("input[name='offEditor']").count() > 0
        disabled = page.locator("input[name='onEditor']").count() > 0
        if enabled == disabled:
            raise RuntimeError("Неизвестное состояние переключателя редактора Rulate")
        return "enabled" if enabled else "disabled"

    def _toggle_editor_and_reload(self, page, *, from_mode: str) -> None:
        # Change the mode only after detecting suspect markup, then reload to
        # avoid sampling a partially updated AJAX editor DOM.
        selector = "input[name='offEditor']" if from_mode == "enabled" else "input[name='onEditor']"
        expected = "input[name='onEditor']" if from_mode == "enabled" else "input[name='offEditor']"
        self._log(f"[RULATE LAYOUT] Переключаю редактор: {from_mode}")
        toggle = page.locator(selector).first
        toggle.wait_for(state="visible", timeout=25_000)
        self._scroll_center(toggle)
        self._before_action_request()
        toggle.evaluate("(el) => el.click()")
        try:
            page.wait_for_function(
                "selector => !!document.querySelector(selector)",
                arg=expected,
                timeout=5_000,
            )
        except Exception:
            # On some Rulate pages the control updates only after navigation.
            # The authoritative check is the state AFTER the reload below.
            self._log("[RULATE LAYOUT] Состояние кнопки уточню после обновления")
        self._check_stop()
        self._before_action_request()
        response = page.reload(wait_until="domcontentloaded", timeout=30_000)
        if self._rate_pacer is not None:
            self._rate_pacer.observe_response(response)
        if response is not None and int(getattr(response, "status", 200) or 200) >= 400:
            raise RuntimeError(f"Rulate: обновление страницы вернуло HTTP {response.status}")
        page.wait_for_timeout(350)
        self._check_stop()
        if self._current_editor_mode(page) == from_mode:
            raise RuntimeError("Rulate не применил переключение редактора после обновления")

    def _read_ckeditor_source_if_possible(self, page) -> str:
        # Last bounded candidate, only for a single-fragment chapter; the
        # original flow opened Source mode but read div.text, not textarea.
        if self._count_fragments(page) > 1:
            return ""
        if self._current_editor_mode(page) == "disabled":
            self._toggle_editor_and_reload(page, from_mode="disabled")
        self._open_edit(page)
        self._check_stop()
        self._switch_to_source_mode(page)
        self._check_stop()
        return str(page.locator("textarea.cke_source").first.input_value(timeout=15_000) or "")

    def collect_current_chapter(self, page) -> str:
        """Use the currently valid layout; toggle/reload only on evidence of damage.

        Do not make an arbitrary choice between different chapter texts. An
        unresolved chapter remains retryable (worker marks error, not synced).
        """
        self._check_stop()
        original = inspect_chapter_html(self._read_chapter_as_displayed(page))
        self._log(f"[RULATE LAYOUT] Первичная версия: {original.summary}")
        if not original.suspicious:
            return ensure_html_paragraph_breaks(original.html)

        self._check_stop()
        editor_mode = self._current_editor_mode(page)
        self._toggle_editor_and_reload(page, from_mode=editor_mode)
        alternate = inspect_chapter_html(self._read_chapter_as_displayed(page))
        self._log(f"[RULATE LAYOUT] После переключения: {alternate.summary}")
        if not alternate.suspicious and same_chapter_text(original, alternate):
            self._log("[RULATE LAYOUT] Восстановлены абзацы; содержимое совпадает")
            return ensure_html_paragraph_breaks(alternate.html)
        if not same_chapter_text(original, alternate) and not alternate.suspicious:
            raise RuntimeError(
                "Rulate: после переключения редактора изменился текст главы; "
                "автоматическая замена запрещена"
            )

        # For single-page chapters, CKEditor's textarea can be a third source
        # of original paragraph tags, without needing to publish/save anything.
        try:
            self._check_stop()
            markup = self._read_ckeditor_source_if_possible(page)
            source = inspect_chapter_html(markup)
            self._log(f"[RULATE LAYOUT] CKEditor Source: {source.summary}")
            if not source.suspicious and same_chapter_text(original, source):
                self._log("[RULATE LAYOUT] Абзацы восстановлены из CKEditor Source")
                return ensure_html_paragraph_breaks(source.html)
        except (InterruptedError, RulateRateLimited):
            raise
        except Exception as exc:
            self._log(f"[RULATE LAYOUT] CKEditor Source недоступен: {exc}")
        raise RuntimeError(
            "Rulate: слитные абзацы или несовпадающие версии текста; "
            "глава не перезаписана и требует повторного сбора/проверки"
        )
