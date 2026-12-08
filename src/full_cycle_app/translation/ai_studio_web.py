from __future__ import annotations

import hashlib
import html
import re
import threading
import time
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup
from PyQt6 import QtCore

from full_cycle_app.browser.runtime import managed_chrome_profile
from full_cycle_app.storage.store import ProjectStore


AI_STUDIO_URL = "https://aistudio.google.com/app/prompts/new_chat"

AI_STUDIO_MODELS: dict[str, dict[str, str]] = {
    "Gemini 2.5 Pro": {
        "id": "model-carousel-row-models/gemini-2.5-pro",
        "fallback": "2.5 Pro",
    },
    "Gemini 3 Pro Preview": {
        "id": "model-carousel-row-models/gemini-3-pro-preview",
        "fallback": "3 Pro",
    },
    "Gemini 3 Flash Preview": {
        "id": "model-carousel-row-models/gemini-3-flash-preview",
        "fallback": "3 Flash",
    },
    "Gemini 2.0 Flash (Old)": {
        "id": "model-carousel-row-models/gemini-flash-latest",
        "fallback": "Flash",
    },
}


def ai_studio_profile_dir(profile_name: str) -> Path:
    clean = re.sub(r"[^0-9A-Za-zА-Яа-я_.-]+", "_", str(profile_name or "Default").strip())
    clean = clean.strip("._") or "Default"
    path = Path.cwd() / "data" / "ai_studio" / "profiles" / clean
    path.mkdir(parents=True, exist_ok=True)
    return path


def list_ai_studio_profiles() -> list[str]:
    root = Path.cwd() / "data" / "ai_studio" / "profiles"
    root.mkdir(parents=True, exist_ok=True)
    names = [item.name for item in root.iterdir() if item.is_dir()]
    if "Default" not in names:
        names.insert(0, "Default")
    return sorted(dict.fromkeys(names), key=lambda value: (value != "Default", value.casefold()))


def _profile_lock_id(profile_name: str) -> int:
    digest = hashlib.sha1(str(profile_name or "Default").encode("utf-8", "ignore")).hexdigest()
    return (int(digest[:8], 16) % 2_000_000_000) + 1


def _strip_ui_noise(text: str) -> str:
    result = str(text or "")
    for marker in ("Content blocked", "thumb_up", "thumb_down"):
        result = result.replace(marker, "")
    return result.strip()


def _strip_code_fence(text: str) -> str:
    value = str(text or "").strip()
    match = re.fullmatch(r"```(?:html|xml|text|markdown)?\s*\n?(.*?)\n?```", value, flags=re.I | re.S)
    return match.group(1).strip() if match else value


def normalize_ai_studio_translation(response: str) -> tuple[str, str]:
    """Return (translated_html, translated_text) from the raw AI Studio model turn."""
    value = _strip_code_fence(_strip_ui_noise(response))
    if not value:
        return "", ""

    looks_html = bool(re.search(r"</?(?:h[1-6]|p|div|br|blockquote|ul|ol|li|em|strong)\b", value, flags=re.I))
    if looks_html:
        soup = BeautifulSoup(value, "html.parser")
        text = soup.get_text("\n", strip=True)
        text = re.sub(r"\n{3,}", "\n\n", text).strip()
        return value.strip(), text

    lines = value.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    nonempty = [line.strip() for line in lines if line.strip()]
    title = nonempty[0] if nonempty else ""
    body_start = 1 if title and re.match(r"^\s*(?:#{1,6}\s*)?Глава\b", title, flags=re.I) else 0
    body_lines = nonempty[body_start:]
    parts: list[str] = []
    if body_start:
        parts.append(f"<h1>{html.escape(title)}</h1>")
    for line in body_lines:
        parts.append(f"<p>{html.escape(line)}</p>")
    if not parts:
        parts = [f"<p>{html.escape(value)}</p>"]
    return "\n".join(parts), value


class AiStudioBrowserError(RuntimeError):
    pass


class AiStudioContentBlocked(AiStudioBrowserError):
    def __init__(self, partial_text: str = "") -> None:
        super().__init__("AI Studio: Content blocked")
        self.partial_text = str(partial_text or "").strip()


class AiStudioPage:
    """Small Playwright facade based on the proven selectors/timing from n21.py."""

    def __init__(self, page, *, log_fn, stop_event: threading.Event, response_timeout: int = 600) -> None:
        self.page = page
        self.log = log_fn
        self.stop_event = stop_event
        self.response_timeout = max(60, min(1800, int(response_timeout or 600)))

    def _check_stop(self) -> None:
        if self.stop_event.is_set():
            raise InterruptedError("Остановлено пользователем")
        try:
            if self.page.is_closed():
                raise AiStudioBrowserError("Chrome/AI Studio был закрыт")
        except AiStudioBrowserError:
            raise
        except Exception as exc:
            raise AiStudioBrowserError("Chrome/AI Studio недоступен") from exc

    def _sleep(self, seconds: float) -> None:
        end = time.monotonic() + max(0.0, float(seconds))
        while time.monotonic() < end:
            self._check_stop()
            time.sleep(min(0.25, max(0.0, end - time.monotonic())))

    def open_and_wait_login(self, timeout_sec: int = 600) -> None:
        self.log("[AI STUDIO] Открываю AI Studio…")
        try:
            self.page.goto(AI_STUDIO_URL, wait_until="domcontentloaded", timeout=120_000)
        except Exception as exc:
            self._check_stop()
            raise AiStudioBrowserError(f"Не удалось открыть AI Studio: {exc}") from exc

        deadline = time.monotonic() + max(60, int(timeout_sec or 600))
        announced = False
        while time.monotonic() < deadline:
            self._check_stop()
            try:
                textarea = self.page.locator("textarea").last
                if textarea.count() > 0 and textarea.is_visible():
                    self.log("[AI STUDIO] Чат готов.")
                    return
            except Exception:
                pass
            if not announced:
                announced = True
                self.log("[AI STUDIO] Если Google просит вход — авторизуйтесь в открытом Chrome. Жду до 10 минут.")
            self._sleep(1.0)
        raise AiStudioBrowserError("AI Studio не стал готов за 10 минут; проверьте авторизацию Google")

    def select_model(self, model_name: str) -> None:
        model_name = str(model_name or "Gemini 2.5 Pro")
        config = AI_STUDIO_MODELS.get(model_name) or AI_STUDIO_MODELS["Gemini 2.5 Pro"]
        try:
            selector = self.page.locator(".model-selector-card").first
            if selector.count() <= 0:
                self.log("[AI STUDIO] Переключатель модели не найден; оставляю текущую модель.")
                return
            selector.click(timeout=15_000)
            self._sleep(0.6)

            target_id = config.get("id") or ""
            if target_id:
                candidate = self.page.locator(f'[id="{target_id}"]')
                if candidate.count() > 0:
                    candidate.first.click(timeout=10_000)
                    self.log(f"[AI STUDIO] Модель: {model_name}")
                    return

            fallback = config.get("fallback") or model_name
            candidates = self.page.get_by_role("button", name=re.compile(re.escape(fallback), re.I))
            if candidates.count() > 0:
                candidates.first.click(timeout=10_000)
                self.log(f"[AI STUDIO] Модель: {model_name}")
                return
            self.log(f"[AI STUDIO] Модель '{model_name}' не найдена в меню; оставляю текущую.")
        except Exception as exc:
            self.log(f"[AI STUDIO] Не удалось выбрать модель: {exc}")

    def close_google_grounding(self) -> None:
        selectors = (
            ".enabled-tool button.ms-button-icon",
            ".enabled-tool .material-symbols-outlined",
            "button[aria-label*='Remove']",
        )
        for selector in selectors:
            try:
                locator = self.page.locator(selector)
                for idx in range(min(locator.count(), 4)):
                    item = locator.nth(idx)
                    if item.is_visible():
                        item.evaluate("el => el.click()")
                        self.log("[AI STUDIO] Google Grounding отключён.")
                        return
            except Exception:
                continue

    def setup_system_instructions(self, text: str) -> None:
        value = str(text or "").strip()
        if not value:
            self.log("[AI STUDIO] System Instructions пусты — пропускаю настройку.")
            return
        self.log("[AI STUDIO] Настраиваю System Instructions…")
        opened = False
        for selector in (
            "button[aria-label='System instructions']",
            "button[aria-label*='instructions' i]",
        ):
            try:
                button = self.page.locator(selector).first
                if button.count() > 0 and button.is_visible():
                    button.click(timeout=10_000)
                    opened = True
                    break
            except Exception:
                continue
        if not opened:
            try:
                button = self.page.get_by_role("button", name=re.compile("System Instructions", re.I)).first
                if button.count() > 0:
                    button.click(timeout=10_000)
                    opened = True
            except Exception:
                pass
        if not opened:
            raise AiStudioBrowserError("Не удалось открыть панель System Instructions")

        self._sleep(0.8)
        textarea = None
        for selector in (
            "textarea[placeholder*='instructions' i]",
            "textarea[placeholder*='инструкц' i]",
        ):
            try:
                candidate = self.page.locator(selector).first
                if candidate.count() > 0 and candidate.is_visible():
                    textarea = candidate
                    break
            except Exception:
                continue
        if textarea is None:
            visible = self.page.locator("textarea:visible")
            if visible.count() > 0:
                textarea = visible.last
        if textarea is None:
            raise AiStudioBrowserError("Поле System Instructions не найдено")

        try:
            textarea.fill(value, timeout=20_000)
        except Exception:
            textarea.evaluate(
                """(el, val) => { el.focus(); el.value = val; el.dispatchEvent(new Event('input', {bubbles:true})); el.dispatchEvent(new Event('change', {bubbles:true})); }""",
                value,
            )

        for selector in ("button[aria-label='Close panel']", "button[aria-label*='Close panel']"):
            try:
                close = self.page.locator(selector).first
                if close.count() > 0 and close.is_visible():
                    close.click(timeout=8_000)
                    self._sleep(0.4)
                    self.log("[AI STUDIO] System Instructions установлены.")
                    return
            except Exception:
                continue
        try:
            self.page.keyboard.press("Escape")
        except Exception:
            pass
        self.log("[AI STUDIO] System Instructions установлены.")

    def _menu_count(self) -> int:
        try:
            return self.page.locator("xpath=//button[.//span[contains(text(), 'more_vert')]]").count()
        except Exception:
            return 0

    def _last_model_turn(self):
        candidates = self.page.locator("div.chat-turn-container.model")
        if candidates.count() > 0:
            return candidates.last
        candidates = self.page.locator("div[class*='chat-turn-container'][class*='model']")
        return candidates.last if candidates.count() > 0 else None

    def _last_progress(self) -> tuple[int, int]:
        try:
            turn = self._last_model_turn()
            if turn is None:
                return 0, 0
            nodes = turn.locator("ms-cmark-node")
            count = nodes.count()
            if count <= 0:
                return 0, 0
            text = nodes.last.inner_text(timeout=3_000) or ""
            return count, len(text.strip())
        except Exception:
            return 0, 0

    def _extract_last_response(self) -> str:
        turn = self._last_model_turn()
        if turn is None:
            return ""
        texts: list[str] = []
        try:
            blocks = turn.locator("div.markdown, div.model-response")
            for idx in range(blocks.count()):
                value = (blocks.nth(idx).inner_text(timeout=3_000) or "").strip()
                if value:
                    texts.append(value)
        except Exception:
            texts = []
        if texts:
            return _strip_ui_noise("\n\n".join(texts))
        try:
            return _strip_ui_noise(turn.inner_text(timeout=5_000) or "")
        except Exception:
            return ""

    def _handle_side_by_side(self) -> None:
        try:
            area = self.page.locator(".inline-preference-option-content")
            if area.count() <= 0 or not area.first.is_visible():
                return
            skip = self.page.get_by_role("button", name=re.compile(r"^Skip$", re.I))
            if skip.count() > 0:
                skip.first.evaluate("el => el.click()")
                self.log("[AI STUDIO] Side-by-Side: Skip.")
        except Exception:
            pass

    def send_and_wait(self, text: str) -> str:
        self._check_stop()
        old_count = self._menu_count()
        textarea = self.page.locator("textarea:visible").last
        if textarea.count() <= 0:
            raise AiStudioBrowserError("Поле ввода AI Studio не найдено")
        try:
            textarea.fill(str(text or ""), timeout=30_000)
        except Exception:
            textarea.evaluate(
                """(el, val) => { el.focus(); el.value = val; el.dispatchEvent(new Event('input', {bubbles:true})); el.dispatchEvent(new Event('change', {bubbles:true})); }""",
                str(text or ""),
            )
        self._sleep(0.25)
        textarea.press("Enter")
        self._sleep(0.1)
        try:
            textarea.press("Control+Enter")
        except Exception:
            pass

        self.log("[AI STUDIO] Жду начало ответа…")
        start_deadline = time.monotonic() + 160
        while time.monotonic() < start_deadline:
            self._check_stop()
            self._handle_side_by_side()
            if self._menu_count() > old_count or self._last_progress() != (0, 0):
                break
            self._sleep(0.8)

        started = time.monotonic()
        progress_last: tuple[int, int] | None = None
        progress_change_ts = time.monotonic()
        saw_progress = False
        disclaimer_seen_ts: float | None = None
        last_log = 0.0

        while time.monotonic() - started < self.response_timeout:
            self._check_stop()
            self._handle_side_by_side()
            now = time.monotonic()

            try:
                errors = self.page.locator(".model-error")
                if errors.count() > 0:
                    error_text = (errors.first.inner_text(timeout=2_000) or "").strip()
                    if "rate limit" in error_text.casefold():
                        raise AiStudioBrowserError("AI Studio rate limit")
                    raise AiStudioBrowserError(error_text or "AI Studio model error")
            except AiStudioBrowserError:
                raise
            except Exception:
                pass

            try:
                turn = self._last_model_turn()
                if turn is not None and turn.get_by_text("Content blocked", exact=False).count() > 0:
                    partial = self._extract_last_response()
                    if partial:
                        self.log("[AI STUDIO] Content blocked: получена частичная генерация, попробую продолжить.")
                    raise AiStudioContentBlocked(partial)
            except AiStudioBrowserError:
                raise
            except Exception:
                pass

            current = self._last_progress()
            if current != (0, 0):
                if not saw_progress:
                    saw_progress = True
                    progress_last = current
                    progress_change_ts = now
                elif progress_last != current:
                    progress_last = current
                    progress_change_ts = now

            try:
                disclaimer = self.page.locator(".chat-hallucinations-disclaimer")
                ready = disclaimer.count() > 0 and disclaimer.last.is_visible()
            except Exception:
                ready = False
            if ready and disclaimer_seen_ts is None:
                disclaimer_seen_ts = now

            stable = now - progress_change_ts
            if ready and saw_progress and stable >= 4.0:
                result = self._extract_last_response()
                if result:
                    return result
            if ready and disclaimer_seen_ts is not None and now - disclaimer_seen_ts >= 12.0:
                result = self._extract_last_response()
                if result:
                    return result
            if not ready and saw_progress and stable >= 150.0:
                result = self._extract_last_response()
                if result:
                    return result

            if now - last_log >= 8.0:
                last_log = now
                self.log(
                    f"[AI STUDIO] Генерация: chunks={current[0]}, last={current[1]}, stable={stable:.0f}s"
                )
            self._sleep(1.0 if ready else 1.8)

        result = self._extract_last_response()
        if result:
            self.log("[AI STUDIO] Таймаут ожидания, но DOM содержит ответ — использую его.")
            return result
        raise AiStudioBrowserError(f"Ответ AI Studio не завершился за {self.response_timeout} секунд")

    def send_translation(self, text: str) -> str:
        """Send one chapter and recover a partially blocked answer with up to two continuations."""
        parts: list[str] = []
        prompt = str(text or "")
        for attempt in range(3):
            try:
                result = self.send_and_wait(prompt)
                if result.strip():
                    parts.append(result.strip())
                return "\n\n".join(part for part in parts if part).strip()
            except AiStudioContentBlocked as blocked:
                partial = str(blocked.partial_text or "").strip()
                if partial:
                    parts.append(partial)
                if attempt >= 2:
                    break
                prompt = (
                    "Продолжи перевод строго с места, где предыдущий ответ оборвался. "
                    "Не повторяй уже переведённую часть, не добавляй пояснений, верни только продолжение перевода."
                )
                self.log(f"[AI STUDIO] Content blocked: continuation {attempt + 1}/2")
        if parts:
            return "\n\n".join(parts).strip()
        raise AiStudioBrowserError("AI Studio: Content blocked без пригодного текста")

    def delete_request_turns(self, baseline_count: int) -> None:
        """Delete turns created after baseline without assuming exactly two/four messages."""
        for _ in range(12):
            self._check_stop()
            count = self._menu_count()
            if count <= baseline_count:
                return
            buttons = self.page.locator("xpath=//button[.//span[contains(text(), 'more_vert')]]")
            if buttons.count() <= 0:
                return
            try:
                button = buttons.last
                button.scroll_into_view_if_needed(timeout=5_000)
                button.evaluate("el => el.click()")
                self._sleep(0.25)
                delete = self.page.get_by_text("Delete", exact=True)
                if delete.count() <= 0:
                    return
                delete.last.evaluate("el => el.click()")
                self._sleep(0.7)
            except Exception:
                return


class AiStudioTranslationWorker(QtCore.QObject):
    log = QtCore.pyqtSignal(str)
    progress = QtCore.pyqtSignal(int)
    stage_changed = QtCore.pyqtSignal(str)
    tasks_changed = QtCore.pyqtSignal(object)
    checkpointed = QtCore.pyqtSignal(object)
    finished = QtCore.pyqtSignal(object)
    failed = QtCore.pyqtSignal(str)

    def __init__(
        self,
        *,
        project_store: ProjectStore,
        project_id: int,
        project_source_id: int,
        chapter_indexes: list[int],
        profile_name: str,
        model_name: str,
        system_instruction: str,
        response_timeout: int = 600,
        clear_turns: bool = True,
    ) -> None:
        super().__init__()
        self.project_store = project_store
        self.project_id = int(project_id or 0)
        self.project_source_id = int(project_source_id or 0)
        self.chapter_indexes = sorted({int(value) for value in chapter_indexes if int(value or 0) > 0})
        self.profile_name = str(profile_name or "Default").strip() or "Default"
        self.model_name = str(model_name or "Gemini 2.5 Pro")
        self.system_instruction = str(system_instruction or "").strip()
        self.response_timeout = max(60, min(1800, int(response_timeout or 600)))
        self.clear_turns = bool(clear_turns)
        self._stop_event = threading.Event()
        self._tasks: list[dict[str, Any]] = []

    @QtCore.pyqtSlot()
    def stop(self) -> None:
        self._stop_event.set()

    def _emit_tasks(self) -> None:
        self.tasks_changed.emit([dict(item) for item in self._tasks])

    def _set_task(self, chapter_index: int, status: str, *, error: str = "") -> None:
        for item in self._tasks:
            if int(item.get("chapter_index") or 0) != int(chapter_index):
                continue
            item["status"] = str(status)
            item["errors"] = {"NETWORK": error} if error and status == "error" else {}
            self._emit_tasks()
            return

    @staticmethod
    def _working_source(chapter: dict) -> str:
        edited = str(chapter.get("edited_source_text") or "")
        if str(chapter.get("edited_at") or "").strip() and edited.strip():
            return edited.strip()
        normalized = str(chapter.get("normalized_source_text") or "")
        if normalized.strip():
            return normalized.strip()
        return str(chapter.get("source_text") or "").strip()

    @staticmethod
    def _request_text(chapter: dict, source: str) -> str:
        title = str(chapter.get("chapter_title") or "").strip()
        if title and not source.lstrip().startswith(title):
            return f"{title}\n\n{source}".strip()
        return source.strip()

    def _save_translation(self, chapter: dict, response: str) -> int:
        translated_html, translated_text = normalize_ai_studio_translation(response)
        if not translated_text.strip():
            raise ValueError("AI Studio вернул пустой перевод")
        source = self._working_source(chapter)
        source_hash = hashlib.sha256(source.encode("utf-8", "ignore")).hexdigest()
        saved = self.project_store.save_chapter_translations(
            project_source_id=self.project_source_id,
            translations=[{
                "chapter_index": int(chapter.get("chapter_index") or 0),
                "translated_html": translated_html,
                "translated_text": translated_text,
                "translation_status": "translated",
                "translation_error": "",
                "translation_source_hash": source_hash,
                "translation_quality_status": "",
                "translation_quality": {"source": "ai_studio_web"},
                "translation_revision_id": 0,
            }],
        )
        return int(saved or 0)

    @QtCore.pyqtSlot()
    def run(self) -> None:
        try:
            if self.project_id <= 0 or self.project_source_id <= 0 or not self.chapter_indexes:
                raise ValueError("Не выбраны главы для AI Studio Web")
            chapters = self.project_store.list_source_chapters_by_indexes(
                self.project_source_id,
                self.chapter_indexes,
                require_saved=True,
            )
            by_index = {int(item.get("chapter_index") or 0): item for item in chapters}
            missing = [index for index in self.chapter_indexes if index not in by_index or not self._working_source(by_index[index])]
            if missing:
                raise ValueError("Нет сохранённого source-текста для глав: " + ", ".join(map(str, missing)))

            self._tasks = []
            for sequence, chapter_index in enumerate(self.chapter_indexes):
                chapter = by_index[chapter_index]
                title = str(chapter.get("chapter_title") or f"Глава {chapter_index}")
                self._tasks.append({
                    "task_id": f"ai-studio-{self.project_source_id}-{chapter_index}",
                    "task_type": "ai_studio_web",
                    "title": f"AI Studio · {title}",
                    "preview": title,
                    "chapter_paths": [f"db://source/{self.project_source_id}/chapter/{chapter_index}"],
                    "chapter_index": chapter_index,
                    "sequence": sequence,
                    "status": "pending",
                    "errors": {},
                })
            self._emit_tasks()
            self.stage_changed.emit("AI Studio Web: запуск Chrome")

            profile_dir = ai_studio_profile_dir(self.profile_name)
            lock_id = _profile_lock_id(self.profile_name)
            completed = 0
            failed = 0
            current_pos = 0
            browser_restarts = 0

            while current_pos < len(self.chapter_indexes) and not self._stop_event.is_set():
                try:
                    with managed_chrome_profile(
                        profile_dir,
                        lock_id,
                        headless=False,
                        extra_args=["--disable-blink-features=AutomationControlled"],
                    ) as (_context, page):
                        browser = AiStudioPage(
                            page,
                            log_fn=self.log.emit,
                            stop_event=self._stop_event,
                            response_timeout=self.response_timeout,
                        )
                        self.stage_changed.emit("AI Studio Web: авторизация/подготовка")
                        browser.open_and_wait_login(timeout_sec=600)
                        browser.select_model(self.model_name)
                        browser.close_google_grounding()
                        browser.setup_system_instructions(self.system_instruction)
                        self.stage_changed.emit("AI Studio Web: перевод")

                        while current_pos < len(self.chapter_indexes) and not self._stop_event.is_set():
                            chapter_index = self.chapter_indexes[current_pos]
                            chapter = by_index[chapter_index]
                            self._set_task(chapter_index, "in_progress")
                            self.log.emit(
                                f"[AI STUDIO] Глава {chapter_index}: отправляю {len(self._working_source(chapter))} символов"
                            )
                            baseline = browser._menu_count()
                            try:
                                response = browser.send_translation(
                                    self._request_text(chapter, self._working_source(chapter))
                                )
                                saved = self._save_translation(chapter, response)
                                if saved <= 0:
                                    current = self.project_store.get_source_chapter(self.project_source_id, chapter_index) or {}
                                    if str(current.get("translation_edited_at") or "").strip():
                                        raise ValueError("Глава защищена ручной редактурой и не была перезаписана")
                                    raise ValueError("Перевод не был сохранён в БД")
                                completed += 1
                                self._set_task(chapter_index, "success")
                                self.checkpointed.emit({
                                    "project_id": self.project_id,
                                    "project_source_id": self.project_source_id,
                                    "chapter_indexes": [chapter_index],
                                    "saved": saved,
                                    "backend": "ai_studio_web",
                                })
                                self.log.emit(f"[AI STUDIO] Глава {chapter_index}: перевод сохранён в БД")
                            except InterruptedError:
                                raise
                            except AiStudioBrowserError:
                                self._set_task(chapter_index, "pending")
                                raise
                            except Exception as exc:
                                failed += 1
                                message = str(exc or "Ошибка перевода")
                                self.project_store.mark_translation_failed(
                                    project_source_id=self.project_source_id,
                                    chapter_indexes=[chapter_index],
                                    error=message,
                                )
                                self._set_task(chapter_index, "error", error=message)
                                self.log.emit(f"[AI STUDIO] Глава {chapter_index}: ошибка: {message}")
                            finally:
                                if self.clear_turns and not self._stop_event.is_set():
                                    try:
                                        browser.delete_request_turns(baseline)
                                    except Exception:
                                        pass
                            current_pos += 1
                            pct = int((current_pos / max(1, len(self.chapter_indexes))) * 100)
                            self.progress.emit(max(0, min(100, pct)))
                    browser_restarts = 0
                except InterruptedError:
                    break
                except Exception as exc:
                    if self._stop_event.is_set():
                        break
                    browser_restarts += 1
                    if browser_restarts > 3:
                        raise AiStudioBrowserError(f"Chrome/AI Studio не удалось восстановить после 3 попыток: {exc}") from exc
                    self.log.emit(
                        f"[AI STUDIO] Browser session потеряна: {exc}. Перезапуск {browser_restarts}/3 через 3 сек."
                    )
                    self.stage_changed.emit("AI Studio Web: восстановление Chrome")
                    time.sleep(3)

            if self._stop_event.is_set():
                for item in self._tasks:
                    if str(item.get("status") or "") == "in_progress":
                        item["status"] = "pending"
                self._emit_tasks()
                self.finished.emit({
                    "stopped": True,
                    "saved": completed,
                    "failed": failed,
                    "project_id": self.project_id,
                    "project_source_id": self.project_source_id,
                    "backend": "ai_studio_web",
                })
                return

            self.progress.emit(100)
            self.finished.emit({
                "stopped": False,
                "saved": completed,
                "failed": failed,
                "project_id": self.project_id,
                "project_source_id": self.project_source_id,
                "backend": "ai_studio_web",
            })
        except Exception as exc:
            self.failed.emit(str(exc or "Ошибка AI Studio Web"))


class AiStudioTranslationController(QtCore.QObject):
    log = QtCore.pyqtSignal(str)
    progress = QtCore.pyqtSignal(int)
    busy = QtCore.pyqtSignal(bool)
    stage_changed = QtCore.pyqtSignal(str)
    translations_checkpointed = QtCore.pyqtSignal(object)
    tasks_changed = QtCore.pyqtSignal(object)
    finished = QtCore.pyqtSignal(object)
    failed = QtCore.pyqtSignal(str)

    def __init__(self, *, project_store: ProjectStore, parent=None) -> None:
        super().__init__(parent)
        self.project_store = project_store
        self._thread: QtCore.QThread | None = None
        self._worker: AiStudioTranslationWorker | None = None
        self._task_snapshot: list[dict] = []
        self._completed_payload: object | None = None
        self._completed_error = ""

    def is_running(self) -> bool:
        return bool(self._thread is not None and self._thread.isRunning())

    def current_task_snapshot(self) -> list[dict]:
        return [dict(item) for item in self._task_snapshot]

    def start(
        self,
        *,
        project_id: int,
        project_source_id: int,
        chapter_indexes: list[int],
        options: dict[str, Any],
    ) -> None:
        if self.is_running():
            raise RuntimeError("AI Studio Web уже выполняет перевод")
        self._task_snapshot = []
        self._completed_payload = None
        self._completed_error = ""
        worker = AiStudioTranslationWorker(
            project_store=self.project_store,
            project_id=project_id,
            project_source_id=project_source_id,
            chapter_indexes=chapter_indexes,
            profile_name=str(options.get("profile_name") or "Default"),
            model_name=str(options.get("model_name") or "Gemini 2.5 Pro"),
            system_instruction=str(options.get("system_instruction") or ""),
            response_timeout=int(options.get("response_timeout") or 600),
            clear_turns=bool(options.get("clear_turns", True)),
        )
        thread = QtCore.QThread(self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.log.connect(self.log)
        worker.progress.connect(self.progress)
        worker.stage_changed.connect(self.stage_changed)
        worker.tasks_changed.connect(self._on_tasks_changed)
        worker.checkpointed.connect(self.translations_checkpointed)
        worker.finished.connect(self._on_worker_finished)
        worker.failed.connect(self._on_worker_failed)
        worker.finished.connect(thread.quit)
        worker.failed.connect(thread.quit)
        worker.finished.connect(worker.deleteLater)
        worker.failed.connect(worker.deleteLater)
        thread.finished.connect(self._on_thread_finished)
        self._thread = thread
        self._worker = worker
        self.busy.emit(True)
        thread.start()

    @QtCore.pyqtSlot(object)
    def _on_tasks_changed(self, tasks: object) -> None:
        if isinstance(tasks, list):
            self._task_snapshot = [dict(item) for item in tasks if isinstance(item, dict)]
        self.tasks_changed.emit(tasks)

    @QtCore.pyqtSlot(object)
    def _on_worker_finished(self, payload: object) -> None:
        self._completed_payload = payload
        self._completed_error = ""

    @QtCore.pyqtSlot(str)
    def _on_worker_failed(self, message: str) -> None:
        self._completed_payload = None
        self._completed_error = str(message or "Ошибка AI Studio Web")

    @QtCore.pyqtSlot()
    def _on_thread_finished(self) -> None:
        thread = self._thread
        self._thread = None
        self._worker = None
        if thread is not None:
            thread.deleteLater()
        self.busy.emit(False)
        if self._completed_error:
            error = self._completed_error
            self._completed_error = ""
            self.failed.emit(error)
            return
        payload = self._completed_payload
        self._completed_payload = None
        self.finished.emit(payload if isinstance(payload, dict) else {})

    def stop(self) -> None:
        worker = self._worker
        if worker is not None:
            worker.stop()

    def shutdown(self) -> None:
        worker = self._worker
        if worker is not None:
            try:
                worker.stop()
            except Exception:
                pass
        thread = self._thread
        if thread is not None and thread.isRunning():
            thread.quit()
            thread.wait(10_000)
        self._thread = None
        self._worker = None
