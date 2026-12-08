from __future__ import annotations

import html
import re
from collections.abc import Callable
from typing import Any


def _scroll_center(locator) -> None:
    # Центрирует existing-контрол перед визуальным JS-click.
    locator.first.evaluate("(el) => el.scrollIntoView({block:'center', inline:'nearest'})")


def _js_click(locator, *, timeout: int = 20_000) -> None:
    # Повторяет existing JS-click, не полагаясь на Playwright actionability поверх Rulate UI.
    locator.first.wait_for(state="attached", timeout=timeout)
    _scroll_center(locator)
    locator.first.evaluate("(el) => el.click()")


class ReimportChapterUploadFlow:
    """Exact chapter reupload sequence ported from blocks/reimport/chapter_upload_worker.py."""

    def __init__(
        self,
        *,
        log: Callable[[str], None],
        check_stop: Callable[[], None],
        goto: Callable[..., Any],
    ):
        # Сохраняет только инфраструктурные callbacks; Rulate-последовательность остаётся existing-like.
        self._log = log
        self._check_stop = check_stop
        self._goto = goto

    @staticmethod
    def clean_chapter_title(title: str) -> str:
        # Нормализует название ровно как старый reimport перед заполнением Chapter_title.
        value = html.unescape(str(title or ""))
        value = value.replace("\xa0", " ")
        return re.sub(r"\s+", " ", value).strip()

    def ensure_editor_enabled(self, page) -> bool:
        # Повторяет existing toggle onEditor -> offEditor и сообщает, пришлось ли переключать режим.
        if page.locator("input[name='offEditor']").count() > 0:
            self._log("✅ Редактор уже включён")
            return False

        self._log("🛠 Включаю редактор...")
        on_btn = page.locator("input[name='onEditor']").first
        on_btn.wait_for(state="visible", timeout=25_000)
        _scroll_center(on_btn)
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

    def open_edit(self, page) -> None:
        # Открывает перевод со страницы главы и при existing toggle повторно заходит в ту же форму.
        self._log("✏️ Открываю редактор перевода...")
        edit_btn = page.locator("div.tools > a.edit[title='Редактировать перевод']").first
        if edit_btn.count() == 0:
            edit_btn = page.locator("div.tools > a.edit").first
        edit_btn.wait_for(state="visible", timeout=25_000)
        _scroll_center(edit_btn)
        edit_btn.evaluate("(el) => el.click()")
        page.wait_for_timeout(600)

        if page.locator("input[name='onEditor']").count() > 0:
            switched = self.ensure_editor_enabled(page)
            if switched:
                self._log("🔁 Повторно открываю форму после включения редактора...")
                edit_btn = page.locator("div.tools > a.edit[title='Редактировать перевод']").first
                if edit_btn.count() == 0:
                    edit_btn = page.locator("div.tools > a.edit").first
                edit_btn.wait_for(state="visible", timeout=25_000)
                _scroll_center(edit_btn)
                edit_btn.evaluate("(el) => el.click()")
                page.wait_for_timeout(800)

    def insert_text_and_save(self, page, html_text: str, attempt: int) -> None:
        # Вставляет HTML в existing CKEditor и нажимает исходный #sendTranslate.
        self._log(f"📝 Вставка текста (попытка {attempt})")
        page.wait_for_selector(".cke_wysiwyg_frame", state="visible", timeout=25_000)
        frame = page.frame_locator(".cke_wysiwyg_frame")
        ok = frame.locator("body").evaluate(
            """(body, html) => {
                let editable = document.querySelector('.cke_editable');
                if (!editable) editable = body;
                if (!editable) return false;

                editable.innerHTML = html;
                editable.dispatchEvent(new Event('input', { bubbles: true }));
                editable.dispatchEvent(new Event('change', { bubbles: true }));
                return true;
            }""",
            html_text,
        )
        if not ok:
            raise RuntimeError("CKEditor body not found")

        send_btn = page.locator("#sendTranslate")
        send_btn.wait_for(state="visible", timeout=25_000)
        self._log("💾 Нажимаю #sendTranslate...")
        _scroll_center(send_btn)
        _js_click(send_btn)

    def wait_text_saved(self, page) -> bool:
        # Проверяет existing-признак сохранения: на странице есть непустой перевод, отличный от source-заглушки 'a'.
        self._log("⏳ Проверяю, что текст реально сохранился...")
        try:
            page.wait_for_timeout(400)
            page.wait_for_function(
                """() => {
                    const nodes = document.querySelectorAll("td.t > div > div.text");
                    if (!nodes.length) return false;

                    for (const el of nodes) {
                        const txt = (el.textContent || "")
                            .replace(/\\s+/g, " ")
                            .trim();

                        if (!txt) continue;
                        if (txt === "a") continue;

                        return true;
                    }

                    return false;
                }""",
                timeout=5_000,
            )
            self._log("✅ Текст подтверждён на странице главы")
            return True
        except Exception:
            self._log("⚠️ Не удалось подтвердить текст на странице")
            return False

    def update_meta_and_prepare_chapter(
        self,
        page,
        *,
        chapter_url: str,
        new_title: str,
        chapter_status: str,
        is_paid: bool,
        is_delayed: bool,
        preserve_settings: bool = False,
    ) -> bool | None:
        # Выполняет existing bridge: /edit -> metadata -> source 'a' -> Далее -> set_translate -> save.
        edit_url = chapter_url.rstrip("/") + "/edit"
        self._log(f"🌐 Открываю форму главы: {edit_url}")
        self._goto(page, edit_url, wait_until="domcontentloaded", timeout=30_000)
        self._check_stop()

        try:
            title_input = page.locator("#Chapter_title").first
            title_input.wait_for(state="visible", timeout=15_000)
            title_input.fill(self.clean_chapter_title(new_title))
            self._log("✅ Название главы обновлено")
        except Exception as exc:
            raise RuntimeError(f"Не удалось заполнить название главы: {exc}") from exc

        remote_is_paid: bool | None = None
        if preserve_settings:
            try:
                subscription = page.locator("input[id^='subscription_']").first
                if subscription.count() > 0:
                    remote_is_paid = bool(subscription.is_checked())
            except Exception:
                self._log("Could not confirm remote paid setting; using cached chapter status")

        if not preserve_settings:
            self._check_stop()
            try:
                status_value = str(chapter_status or "3")
                status_sel = page.locator("#Chapter_status").first
                if status_sel.count() > 0:
                    status_sel.select_option(status_value)
                    self._log(f"✅ Статус главы установлен: {status_value}")
            except Exception as exc:
                self._log(f"⚠️ Не удалось выставить статус главы: {exc}")

            self._check_stop()
            try:
                cb = page.locator("input[id^='subscription_']").first
                if cb.count() > 0:
                    checked = cb.is_checked()
                    if is_paid and not checked:
                        cb.click(force=True)
                    elif not is_paid and checked:
                        cb.click(force=True)
                    self._log(f"✅ Подписка: {'ON' if is_paid else 'OFF'}")
            except Exception as exc:
                self._log(f"⚠️ Не удалось выставить подписку: {exc}")

            self._check_stop()
            try:
                cb = page.locator("input[id^='post_open_']").first
                if cb.count() > 0:
                    checked = cb.is_checked()
                    if is_delayed and not checked:
                        cb.click(force=True)
                    elif not is_delayed and checked:
                        cb.click(force=True)
                    self._log(f"✅ Отложенные: {'ON' if is_delayed else 'OFF'}")
            except Exception as exc:
                self._log(f"⚠️ Не удалось выставить отложенные: {exc}")

        self._check_stop()
        self._log("💾 Сохраняю форму главы...")
        btn = page.locator("button[name='yt0']").first
        if btn.count() > 0:
            btn.wait_for(state="visible", timeout=10_000)
            _scroll_center(btn)
            _js_click(btn)
        else:
            btn = page.locator("button[type='submit']").first
            btn.wait_for(state="visible", timeout=10_000)
            _scroll_center(btn)
            _js_click(btn)

        self._check_stop()
        self._log("⏳ Жду поле #TextSource_text...")
        page.wait_for_selector("#TextSource_text", state="visible", timeout=25_000)
        self._log("✍️ Вставляю заглушку 'a' в #TextSource_text...")
        ok = page.evaluate(
            """() => {
                const el = document.getElementById('TextSource_text');
                if (!el) return false;
                el.value = 'a';
                el.dispatchEvent(new Event('input', { bubbles: true }));
                el.dispatchEvent(new Event('change', { bubbles: true }));
                return true;
            }"""
        )
        if not ok:
            raise RuntimeError("Не найдено поле #TextSource_text")

        self._check_stop()
        self._log("➡️ Нажимаю 'Далее'...")
        next_btn = page.locator("button:has-text('Далее')").first
        if next_btn.count() == 0:
            next_btn = page.locator("button[type='submit']").first
        next_btn.wait_for(state="visible", timeout=15_000)
        _scroll_center(next_btn)
        _js_click(next_btn)

        self._check_stop()
        self._log("⏳ Жду #set_translate...")
        page.wait_for_selector("#set_translate", state="attached", timeout=25_000)
        self._log("☑️ Проверяю set_translate...")
        page.evaluate(
            """() => {
                const el = document.getElementById('set_translate');
                if (el && !el.checked) el.click();
            }"""
        )

        self._check_stop()
        self._log("💾 Сохраняю import...")
        save_btn = page.locator("button.btn.save").first
        if save_btn.count() == 0:
            save_btn = page.locator("button:has-text('Сохранить')").first
        if save_btn.count() == 0:
            save_btn = page.locator("button[type='submit']").first
        save_btn.wait_for(state="visible", timeout=15_000)
        _scroll_center(save_btn)
        _js_click(save_btn)

        self._check_stop()
        self._log("⏳ Жду возврат на URL главы...")
        page.wait_for_url(chapter_url.rstrip("/"), timeout=30_000)
        self._log("✅ Подготовка главы завершена")
        return remote_is_paid

    def reupload(
        self,
        page,
        *,
        chapter_url: str,
        new_title: str,
        html_text: str,
        chapter_status: str,
        is_paid: bool,
        is_delayed: bool,
        preserve_settings: bool = False,
    ) -> bool | None:
        # Выполняет весь existing reimport reupload без добавочных шагов текущего uploader-а.
        remote_is_paid = self.update_meta_and_prepare_chapter(
            page,
            chapter_url=chapter_url,
            new_title=new_title,
            chapter_status=chapter_status,
            is_paid=is_paid,
            is_delayed=is_delayed,
            preserve_settings=preserve_settings,
        )
        self._check_stop()
        self.open_edit(page)
        self._check_stop()
        self.insert_text_and_save(page, html_text, 1)
        self._check_stop()
        saved = self.wait_text_saved(page)
        self._check_stop()
        if not saved:
            self._log("⚠️ Текст не появился. Retry...")
            self.open_edit(page)
            self._check_stop()
            self.insert_text_and_save(page, html_text, 2)
            self._check_stop()
            saved = self.wait_text_saved(page)
            self._check_stop()
        if not saved:
            raise RuntimeError("Текст главы не появился")
        return remote_is_paid
