from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
import re
import time
from typing import Any, Callable

from full_cycle_app.browser.profiles import get_profiles_root, safe_login_fragment

from .models import BoostySubscriptionLevel

BOOSTY_BASE_URL = "https://boosty.to"
BOOSTY_TITLE_SELECTOR = '[data-test-id="TITLE"]'
BOOSTY_EDITOR_ROOT_SELECTOR = '[data-test-id="RICHEDITOR:ROOT"]'
BOOSTY_EDITOR_JS_SELECTOR = '[data-test-id="RICHEDITOR:EDITOR_JS"]'
BOOSTY_ACCESS_ROOT_SELECTOR = '[data-test-id="ACCESSLEVELS:root"]'
BOOSTY_LEVEL_ROOT_SELECTOR = '[data-test-id="SUBSCRIPTIONLEVELSSELECT:root"]'
BOOSTY_PUBLISH_BUTTON_SELECTOR = '[data-test-id="COMMON_BLOGPOST_BLOGPOSTFORM:PUBLISH_BUTTON"]'
BOOSTY_DATE_ROOT_SELECTOR = '[data-test-id="COMMON_DATENOWORDEFERREDSELECTOR:ROOT"]'
BOOSTY_TAG_INPUT_SELECTOR = 'input[placeholder*="Введите теги"]'
_BOOSTY_TAG_INPUT_NAME_RE = re.compile(r"Введите\s+теги\s+через\s+Enter", re.IGNORECASE)

_ACCESS_LABELS = {
    "public": "Открыт для всех",
    "subscribers": "Только подписчики",
    "subscribers_or_once": "Подписчики или разовая оплата",
    "once": "Только разовая оплата",
}

_RU_MONTHS_GENITIVE = (
    "января",
    "февраля",
    "марта",
    "апреля",
    "мая",
    "июня",
    "июля",
    "августа",
    "сентября",
    "октября",
    "ноября",
    "декабря",
)
_RU_MONTHS_NOMINATIVE = (
    "ЯНВАРЬ",
    "ФЕВРАЛЬ",
    "МАРТ",
    "АПРЕЛЬ",
    "МАЙ",
    "ИЮНЬ",
    "ИЮЛЬ",
    "АВГУСТ",
    "СЕНТЯБРЬ",
    "ОКТЯБРЬ",
    "НОЯБРЬ",
    "ДЕКАБРЬ",
)


class BoostyBrowserError(RuntimeError):
    pass


class BoostyAuthRequiredError(BoostyBrowserError):
    pass


class BoostyDomError(BoostyBrowserError):
    pass


class BoostyPublishUncertainError(BoostyBrowserError):
    """The publish button was clicked but Boosty did not yield a definitive result."""


class BoostyCancelledBeforePublish(BoostyBrowserError):
    """A stop request was honored before the remote publish button was clicked."""


def normalized_boosty_lines(text: str) -> list[str]:
    """Preserve original paragraph and blank-line boundaries for Editor.js."""
    value = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    value = value.replace("\u2028", "\n").replace("\u2029", "\n").strip("\n")
    return value.split("\n") if value.strip() else []


def _editor_line_signature(line: str) -> str:
    # Editor.js/Chrome can replace ordinary spaces with nbsp to preserve spacing.
    # Never collapse line boundaries: they are part of the book's layout.
    return re.sub(r"[ \t\u00a0]+", " ", str(line or "")).strip()


def editor_lines_match(expected: list[str], actual: list[str]) -> bool:
    return len(expected) == len(actual) and all(
        _editor_line_signature(left) == _editor_line_signature(right)
        for left, right in zip(expected, actual)
    )


@dataclass(frozen=True)
class BoostyPublishResult:
    remote_url: str
    scheduled: bool


def boosty_browser_owner_id(account_id: int) -> int:
    """Return a profile-lock id that cannot collide with Rulate account ids."""
    aid = int(account_id or 0)
    if aid <= 0:
        raise ValueError("Некорректный Boosty account_id")
    return 20_000_000 + aid


def default_boosty_profile_dir(creator_slug: str) -> Path:
    slug = safe_login_fragment(str(creator_slug or "").strip().strip("/")) or "creator"
    path = get_profiles_root() / f"boosty_{slug}"
    path.mkdir(parents=True, exist_ok=True)
    return path


def parse_boosty_datetime(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    text = str(value or "").strip()
    if not text:
        raise ValueError("Пустая дата публикации")
    return datetime.fromisoformat(text)


def russian_calendar_day_pattern(value: datetime) -> re.Pattern[str]:
    month = _RU_MONTHS_GENITIVE[value.month - 1]
    return re.compile(rf"^{value.day}\s+{re.escape(month)}\s+{value.year}(?:\s*г\.?)?$", re.IGNORECASE)


def parse_subscription_level_text(text: str) -> tuple[str, str] | None:
    lines = [line.strip() for line in str(text or "").replace("\xa0", " ").splitlines() if line.strip()]
    if not lines:
        return None
    price_index = next((i for i, line in enumerate(lines) if "₽" in line or re.search(r"\bот\s*\d", line, re.I)), -1)
    if price_index <= 0:
        return None
    name = " ".join(lines[:price_index]).strip()
    price = " ".join(lines[price_index:]).strip()
    if not name or len(name) > 120:
        return None
    return name, price


def _compact_signature(text: str) -> str:
    return re.sub(r"\s+", "", str(text or ""))


def boosty_tag_from_post_title(title: str) -> str:
    """Return the book title used as the Boosty tag from `Book title(part)` post title."""
    value = str(title or "").strip()
    value = re.sub(r"\s*\(\d+\)\s*$", "", value).strip()
    if not value:
        raise ValueError("Не удалось определить название книги для тега Boosty")
    return value



def _utf16_units(text: str) -> int:
    """HTML input.maxLength is measured in UTF-16 code units, not Python chars."""
    return sum(2 if ord(char) > 0xFFFF else 1 for char in text)


def _utf16_prefix(text: str, budget: int) -> str:
    used = 0
    result: list[str] = []
    for char in text:
        width = 2 if ord(char) > 0xFFFF else 1
        if used + width > budget:
            break
        result.append(char)
        used += width
    return "".join(result)


def boosty_title_for_limit(title: str, max_units: int) -> str:
    """Fit only the book name, reserving the full `(part)` suffix.

    The title form uses UTF-16 input length limits. The part suffix, e.g.
    `(12)`, must survive truncation because it identifies the post in a series.
    """
    text = str(title or "").strip()
    limit = int(max_units)
    if not text:
        raise ValueError("Пустой заголовок Boosty")
    if limit <= 0:
        raise BoostyDomError("Boosty не позволяет вводить заголовок (maxlength=0)")
    if _utf16_units(text) <= limit:
        return text

    part = re.fullmatch(r"(?s)(.*?)(\s*\(\d+\))", text)
    suffix = part.group(2) if part else ""
    book_name = (part.group(1) if part else text).rstrip()
    available = limit - _utf16_units(suffix)
    if available < 1:
        raise BoostyDomError(
            f"Лимит заголовка Boosty ({limit}) не вмещает номер части {suffix!r} "
            "и название книги; публикация остановлена"
        )
    # The ellipsis makes the shortening visible without cutting off `(part)`.
    ellipsis = "…" if available >= 2 else ""
    prefix = _utf16_prefix(book_name, available - _utf16_units(ellipsis)).rstrip()
    if not prefix:
        # Very short limits should retain at least one letter and `(part)`.
        ellipsis = ""
        prefix = _utf16_prefix(book_name, available).rstrip()
    if not prefix:
        raise BoostyDomError("Не удалось уместить название книги с номером части")
    result = prefix + ellipsis + suffix
    if _utf16_units(result) > limit:
        raise BoostyDomError("Ошибка расчёта длины заголовка Boosty")
    return result


def _title_field_limit(field) -> int | None:
    """Get a real HTML maxLength; never guess a fixed platform limit."""
    try:
        declared = field.get_attribute("maxlength")
    except Exception:
        declared = None
    if declared is not None:
        try:
            value = int(str(declared).strip())
            if value >= 0:
                return value
        except ValueError:
            pass
    try:
        value = field.evaluate("element => element.maxLength")
        value = int(value)
        if value >= 0:
            return value
    except Exception:
        # A custom editor may not expose an HTML input.maxLength property.
        pass
    return None



def _visible(locator) -> bool:
    try:
        return locator.count() > 0 and locator.is_visible()
    except Exception:
        return False


class BoostyWebClient:
    """Synchronous Playwright boundary for Boosty's new-post form."""

    def __init__(
        self,
        page,
        *,
        creator_slug: str,
        status: Callable[[str], None] | None = None,
        auth_status: Callable[[str], None] | None = None,
        trace: Callable[[str, dict], None] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ):
        self.page = page
        self.creator_slug = str(creator_slug or "").strip().strip("/")
        if not self.creator_slug:
            raise ValueError("creator_slug не задан")
        self.status = status or (lambda _message: None)
        self.auth_status = auth_status or (lambda _status: None)
        self._last_auth_status = ""
        self.trace = trace
        self.should_stop = should_stop or (lambda: False)
        self.last_stage = "init"
        self._checkpoint_at = time.monotonic() if trace is not None else None
        # Only a field positively identified as a tag input may be cleared.
        # Reset between posts: the previous Playwright locator belongs to old DOM.
        self._last_tag_input = None

    def _emit_auth_status(self, value: str) -> None:
        status = str(value or "").strip().lower()
        if not status or status == self._last_auth_status:
            return
        self._last_auth_status = status
        self.auth_status(status)


    def _checkpoint(self, stage: str, **details) -> None:
        self.last_stage = stage
        if self.trace is None:
            return
        now = time.monotonic()
        if self._checkpoint_at is not None:
            details.setdefault("elapsed_ms", round((now - self._checkpoint_at) * 1000))
        self._checkpoint_at = now
        try:
            self.trace(stage, details)
        except Exception:
            # Diagnostic logging must never interrupt a valid publishing operation.
            pass

    def _check_stop_before_submit(self) -> None:
        if self.should_stop():
            raise BoostyCancelledBeforePublish(
                "Остановка выполнена до отправки: часть осталась готовой к публикации."
            )

    @property
    def new_post_url(self) -> str:
        return f"{BOOSTY_BASE_URL}/{self.creator_slug}/new-post"

    def open_new_post(self, *, wait_for_login: bool = True, login_timeout_ms: int = 15 * 60 * 1000) -> None:
        self._last_tag_input = None
        self.status("Открываю форму нового поста Boosty…")
        try:
            self.page.goto(self.new_post_url, wait_until="domcontentloaded", timeout=60_000)
        except Exception:
            # OAuth/login can replace or close the original tab.  The wait loop below
            # recovers another live page from the same persistent context when possible.
            pass
        self._wait_for_editor_form(wait_for_login=wait_for_login, timeout_ms=login_timeout_ms)

    def _live_page(self):
        try:
            if self.page is not None and not self.page.is_closed():
                return self.page
        except Exception:
            pass
        try:
            context = self.page.context
            for candidate in reversed(context.pages):
                try:
                    if not candidate.is_closed():
                        self.page = candidate
                        return candidate
                except Exception:
                    continue
        except Exception:
            pass
        return None

    def _wait_for_editor_form(self, *, wait_for_login: bool, timeout_ms: int) -> None:
        timeout_seconds = max(1.0, timeout_ms / 1000.0)
        deadline = time.monotonic() + timeout_seconds
        login_message_sent = False
        saw_auth_flow = False

        while time.monotonic() < deadline:
            page = self._live_page()
            if page is None:
                raise BoostyBrowserError("Chrome Boosty был закрыт. Откройте профиль снова и повторите операцию.")

            try:
                title = page.locator(BOOSTY_TITLE_SELECTOR).first
                if _visible(title):
                    self._emit_auth_status("authorized")
                    page.wait_for_selector(BOOSTY_EDITOR_ROOT_SELECTOR, state="visible", timeout=30_000)
                    return
            except Exception:
                # A login provider can swap tabs between the locator lookup and the
                # next operation. Recover on the next loop instead of aborting.
                time.sleep(0.35)
                continue

            try:
                url = str(page.url or "")
            except Exception:
                url = ""
            lowered = url.lower()
            auth_like = any(piece in lowered for piece in (
                "/login", "/auth", "passport", "oauth", "id.vk.com",
                "accounts.google", "yandex.ru/auth", "mail.ru/oauth",
            ))
            if auth_like:
                saw_auth_flow = True
                self._emit_auth_status("auth_required")
                if wait_for_login and not login_message_sent:
                    self.status(
                        "Boosty требует вход. Завершите авторизацию в открытом Chrome; "
                        "программа не будет переключать или перезагружать страницу."
                    )
                    login_message_sent = True

            if not wait_for_login and time.monotonic() + 0.6 >= deadline:
                self._emit_auth_status("auth_required")
                raise BoostyAuthRequiredError(
                    "Boosty не открыл форму поста. Нажмите 'Открыть профиль Boosty', "
                    "войдите вручную, закройте Chrome и затем нажмите 'Обновить уровни'."
                )

            # Do not use page.wait_for_timeout here: OAuth may close the current tab,
            # which used to surface as 'Target page, context or browser has been closed'.
            time.sleep(0.5)

        self._emit_auth_status("auth_required")
        if wait_for_login or saw_auth_flow:
            raise BoostyAuthRequiredError(
                "Не удалось подтвердить вход Boosty. Откройте профиль Boosty и войдите вручную."
            )
        raise BoostyDomError("Не найдена форма создания поста Boosty")

    def discover_subscription_levels(self) -> list[BoostySubscriptionLevel]:
        self.status("Считываю уровни подписки Boosty…")
        root = self.page.locator(BOOSTY_LEVEL_ROOT_SELECTOR).first
        if not _visible(root):
            raise BoostyDomError("Не найден выбор уровня подписки")
        listbox = root.locator('[role="listbox"]').first
        (listbox if _visible(listbox) else root).click()
        self.page.wait_for_timeout(350)

        raw: list[tuple[str, str]] = []
        options = self.page.locator('[role="option"]:visible')
        try:
            for index in range(options.count()):
                option = options.nth(index)
                raw.append((
                    option.inner_text(timeout=1500),
                    option.get_attribute("data-value")
                    or option.get_attribute("data-id")
                    or option.get_attribute("value")
                    or option.get_attribute("id")
                    or "",
                ))
        except Exception:
            raw = []

        if not raw:
            try:
                items = self.page.evaluate(
                    """() => {
                        const visible = (el) => {
                            const s = getComputedStyle(el);
                            const r = el.getBoundingClientRect();
                            return s.visibility !== 'hidden' && s.display !== 'none' && r.width > 0 && r.height > 0;
                        };
                        const root = document.querySelector('[data-test-id="SUBSCRIPTIONLEVELSSELECT:root"]');
                        const rr = root ? root.getBoundingClientRect() : {top: 0};
                        const nodes = Array.from(document.querySelectorAll('[role="listbox"], [role="menu"], li, button, div'));
                        const out = [];
                        for (const el of nodes) {
                            if (!visible(el)) continue;
                            const text = (el.innerText || '').trim();
                            if (!text || text.length > 180 || (!text.includes('₽') && !/\\bот\\s*\\d/i.test(text))) continue;
                            const r = el.getBoundingClientRect();
                            if (r.bottom < rr.top - 20) continue;
                            const childSame = Array.from(el.children || []).some(ch => {
                                const t = (ch.innerText || '').trim();
                                return t && t !== text && t.length < text.length && (t.includes('₽') || /\\bот\\s*\\d/i.test(t));
                            });
                            if (childSame) continue;
                            out.push({text, key: el.getAttribute('data-value') || el.getAttribute('data-id') || el.id || ''});
                        }
                        return out;
                    }"""
                )
                raw = [(str(item.get("text") or ""), str(item.get("key") or "")) for item in (items or [])]
            except Exception:
                raw = []

        levels: list[BoostySubscriptionLevel] = []
        seen: set[str] = set()
        for text, remote_key in raw:
            parsed = parse_subscription_level_text(text)
            if not parsed:
                continue
            name, price = parsed
            key = name.casefold()
            if key in seen:
                continue
            seen.add(key)
            levels.append(BoostySubscriptionLevel(name=name, price_text=price, remote_key=remote_key, sort_order=len(levels)))

        try:
            self.page.keyboard.press("Escape")
        except Exception:
            pass
        if not levels:
            raise BoostyDomError("Не удалось извлечь уровни подписки из формы Boosty")
        return levels

    def set_title(self, title: str) -> str:
        """Enter the post title, preserving the part number if Boosty truncates it.

        Use DOM maxLength when present. Some reactive editors cap their value
        without exposing maxLength; infer that limit only from an observed
        *strict prefix*, then fill a newly composed title with its part suffix.
        Unrelated mutations remain hard errors rather than silently publishing
        an unexpected title.
        """
        original = str(title or "").strip()
        if not original:
            raise ValueError("Пустой заголовок Boosty")
        field = self.page.locator(BOOSTY_TITLE_SELECTOR).first
        field.wait_for(state="visible", timeout=20_000)
        limit = _title_field_limit(field)
        desired = boosty_title_for_limit(original, limit) if limit is not None else original

        for attempt in range(2):
            field.fill(desired)
            observed = str(field.input_value() or "")
            if observed != desired:
                # Wait for the controlled React input to settle on a new value.
                try:
                    self.page.wait_for_timeout(120)
                    observed = str(field.input_value() or "")
                except Exception:
                    pass
            if observed == desired:
                if desired != original:
                    self._checkpoint(
                        "title_shortened", original_length=_utf16_units(original),
                        effective_length=_utf16_units(desired), input_limit=limit,
                    )
                    self.status(f"Boosty: название сокращено до {desired!r}; номер части сохранён")
                return desired

            # Only a genuine prefix truncation proves an implicit lower cap.
            if not observed or not desired.startswith(observed) or len(observed) >= len(desired):
                raise BoostyDomError(
                    "Boosty изменил заголовок не как при ограничении длины: "
                    f"ожидалось {_utf16_units(desired)} символов UTF-16, "
                    f"получено {_utf16_units(observed)}. Пост НЕ отправлен."
                )
            if attempt == 1:
                break
            limit = _utf16_units(observed)
            desired = boosty_title_for_limit(original, limit)
        raise BoostyDomError(
            "Boosty продолжает обрезать заголовок после сокращения названия; "
            "публикация остановлена"
        )

    def _editor_blocks(self) -> list[str]:
        """Read Editor.js paragraph blocks, not a visually flattened text node."""
        editor = self.page.locator(BOOSTY_EDITOR_JS_SELECTOR).first
        try:
            return editor.evaluate("""root => Array.from(
                root.querySelectorAll('.ce-block .ce-paragraph')
            ).map(node => node.innerText ?? node.textContent ?? '')""")
        except Exception:
            return []

    def _verify_editor_body(self, body: str) -> None:
        expected = normalized_boosty_lines(body)
        if not expected:
            raise BoostyDomError("Пустой текст поста")
        actual = self._editor_blocks()
        self._checkpoint("body_check", expected_blocks=len(expected), actual_blocks=len(actual))
        if not actual:
            # A single-line, older Editor.js field may expose no paragraph selector.
            if len(expected) == 1 and _editor_line_signature(self._editor_text()) == _editor_line_signature(expected[0]):
                return
            raise BoostyDomError(
                "Boosty не показал блоки Editor.js: структуру абзацев проверить нельзя. "
                "Пост НЕ отправлен."
            )
        if not editor_lines_match(expected, actual):
            first = next((i + 1 for i, (a, b) in enumerate(zip(expected, actual))
                          if _editor_line_signature(a) != _editor_line_signature(b)),
                         min(len(expected), len(actual)) + 1)
            self._checkpoint("body_mismatch", expected_blocks=len(expected),
                             actual_blocks=len(actual), first_mismatch=first)
            raise BoostyDomError(
                f"Boosty исказил переносы строк или текст: ожидалось {len(expected)} "
                f"блоков, получено {len(actual)}, первое расхождение в строке {first}. "
                "Публикация отменена, текст не обрезался."
            )

    def set_body(self, body: str) -> None:
        """Insert each source line into a distinct Editor.js paragraph.

        keyboard.insert_text(multiline_text) used to create one huge paragraph;
        _compact_signature then hid lost line breaks. Enter creates actual Editor.js
        blocks, including empty blocks for blank lines between chapters.
        """
        lines = normalized_boosty_lines(body)
        if not lines:
            raise ValueError("Пустой текст Boosty-поста")
        self._checkpoint("body_start", body_chars=len(body), lines=len(lines))
        editor = self.page.locator(BOOSTY_EDITOR_JS_SELECTOR).first
        editor.wait_for(state="visible", timeout=20_000)
        editable = editor.locator('[contenteditable="true"]').first
        if not _visible(editable):
            redactor = editor.locator(".codex-editor__redactor").first
            if not _visible(redactor):
                raise BoostyDomError("Не найдено поле текста Editor.js")
            redactor.click()
            editable = editor.locator('[contenteditable="true"]').first
        if not _visible(editable):
            raise BoostyDomError("Editor.js не создал редактируемый блок")

        editable.click()
        self.page.keyboard.press("Control+A")
        self.page.keyboard.press("Backspace")
        for index, line in enumerate(lines):
            self._check_stop_before_submit()
            if index:
                self.page.keyboard.press("Enter")
            if line:
                self.page.keyboard.insert_text(line)
            if index and index % 100 == 0:
                self.status(f"Boosty: вставлено {index + 1} из {len(lines)} строк…")
        # Reading back individual blocks verifies *boundaries*, not only letters.
        self.page.wait_for_timeout(150)
        self._verify_editor_body(body)
        self._checkpoint("body_complete", body_chars=len(body), blocks=len(lines))

    def _editor_text(self) -> str:
        editor = self.page.locator(BOOSTY_EDITOR_JS_SELECTOR).first
        try:
            return str(editor.inner_text(timeout=5000) or "")
        except Exception:
            return ""

    def _locate_tag_input(self, *, timeout_ms: int = 1500):
        """Locate an actual tag field once, without scrolling the entire page.

        The former 20-second loop forced window.scrollTo(scrollHeight) every
        300 ms. On a long Editor.js post this could keep shifting the page and
        make publication appear frozen. A tag is optional: never scroll to the
        bottom, search arbitrary maxlength inputs or wait for lazy loading.
        """
        # Prefer exact tag-specific CSS before semantic fallbacks; accessibility
        # labels vary across Boosty versions. All selectors are scoped to tags.
        candidates = [
            self.page.locator(BOOSTY_TAG_INPUT_SELECTOR),
            self.page.locator(
                'input[placeholder*="тег" i], textarea[placeholder*="тег" i], '
                '[role="textbox"][aria-label*="тег" i], '
                '[contenteditable="true"][data-placeholder*="тег" i], '
                'input[name*="tag" i], [data-test-id*="tag" i] input'
            ),
        ]
        try:
            candidates.append(self.page.get_by_placeholder(_BOOSTY_TAG_INPUT_NAME_RE))
        except Exception:
            pass
        try:
            candidates.append(self.page.get_by_role("textbox", name=_BOOSTY_TAG_INPUT_NAME_RE))
        except Exception:
            pass
        for locator in candidates:
            try:
                count = min(locator.count(), 4)
            except Exception:
                continue
            for index in range(count - 1, -1, -1):
                field = locator.nth(index)
                if _visible(field):
                    self._last_tag_input = field
                    return field
        raise BoostyDomError(
            "Поле тегов Boosty не найдено без прокрутки; пропускаю необязательный тег."
        )

    def set_tag(self, tag_name: str) -> str:
        """Try to commit a short book tag. Failure is handled by set_optional_tag."""
        raw = str(tag_name or "").strip()
        if not raw:
            raise ValueError("Пустой тег Boosty")

        field = self._locate_tag_input()
        max_length = 40
        try:
            attr = str(field.get_attribute("maxlength") or "").strip()
            if attr.isdigit() and int(attr) > 0:
                max_length = min(max_length, int(attr))
        except Exception:
            pass

        applied = raw[:max_length].rstrip()
        if len(raw) > max_length:
            self.status(
                f"Boosty: длинное название сокращено только для тега до {max_length} символов: {applied}"
            )
        if not applied:
            raise BoostyDomError("После сокращения тег Boosty оказался пустым")

        field.fill(applied, timeout=2500)
        try:
            current = str(field.input_value(timeout=1500) or "")
        except Exception:
            current = str(field.inner_text(timeout=1500) or "")
        if current != applied:
            raise BoostyDomError("Boosty отклонил введённый тег")
        field.press("Enter", timeout=2500)
        self.page.wait_for_timeout(150)
        # The input clears after a committed chip; never insist on locating a
        # surrounding <section>, since Boosty often renders tags within <div>.
        try:
            remaining = str(field.input_value(timeout=1500) or "").strip()
        except Exception:
            remaining = str(field.inner_text(timeout=1500) or "").strip()
        if remaining:
            raise BoostyDomError("Boosty не подтвердил добавление тега")
        self.status(f"Boosty: добавлен тег {applied}")
        return applied

    def set_optional_tag(self, tag_name: str) -> str | None:
        """Try the tag once. Missing/invalid tags must not stop a whole part."""
        if not str(tag_name or "").strip():
            self._checkpoint("tag_skipped", tag_applied=False)
            return None
        try:
            applied = self.set_tag(tag_name)
            self._checkpoint("tag_applied", tag_applied=True)
            return applied
        except BoostyAuthRequiredError:
            raise
        except Exception as exc:
            self.status(f"Boosty: тег пропущен ({exc}). Перехожу к публикации без тега.")
            self._clear_uncommitted_tag_input()
            self._checkpoint("tag_skipped", tag_applied=False)
            return None

    def _clear_uncommitted_tag_input(self) -> None:
        """Clear only the tag field already found; never search/scroll again."""
        field = self._last_tag_input
        if field is None:
            return
        try:
            try:
                value = str(field.input_value(timeout=750) or "")
            except Exception:
                value = str(field.inner_text(timeout=750) or "")
            if value.strip():
                field.fill("", timeout=1250)
        except Exception as exc:
            self.status(f"Boosty: не удалось очистить незавершённый тег: {exc}")

    def _tag_exists(self, tag_name: str) -> bool:
        """Optional quick query for tests/diagnostics; never performs scrolling."""
        field = self._last_tag_input
        if field is None or not str(tag_name or "").strip():
            return False
        try:
            # Search only the closest tag widget, not the entire giant post.
            root = field.locator("xpath=ancestor::*[contains(@data-test-id, 'TAG')][1]")
            if root.count() > 0:
                matches = root.get_by_text(tag_name, exact=True)
                return any(_visible(matches.nth(i)) for i in range(matches.count()))
        except Exception:
            pass
        return False

    def set_access_mode(self, access_mode: str) -> None:
        mode = str(access_mode or "subscribers").strip().lower()
        label = _ACCESS_LABELS.get(mode)
        if not label:
            raise ValueError(f"Неизвестный режим доступа Boosty: {access_mode}")
        root = self.page.locator(BOOSTY_ACCESS_ROOT_SELECTOR).first
        if not _visible(root):
            raise BoostyDomError("Не найден блок 'Кто может смотреть'")
        radios = root.get_by_role("radio", name=label)
        if radios.count() > 0:
            radio = radios.first
            try:
                if not radio.is_checked():
                    radio.check(force=True)
            except Exception:
                radio.click(force=True)
            return
        text = root.get_by_text(label, exact=True)
        if text.count() <= 0:
            raise BoostyDomError(f"Не найден режим доступа '{label}'")
        text.first.click()

    def set_subscription_level(self, level_name: str) -> None:
        name = str(level_name or "").strip()
        if not name:
            raise ValueError("Не выбран уровень подписки Boosty")
        root = self.page.locator(BOOSTY_LEVEL_ROOT_SELECTOR).first
        if not _visible(root):
            raise BoostyDomError("Не найден выбор уровня подписки")
        listbox = root.locator('[role="listbox"]').first
        (listbox if _visible(listbox) else root).click()
        self.page.wait_for_timeout(250)

        matches = self.page.get_by_text(name, exact=True)
        selected = False
        for index in range(matches.count() - 1, -1, -1):
            item = matches.nth(index)
            if not _visible(item):
                continue
            try:
                item.click()
                selected = True
                break
            except Exception:
                continue
        if not selected:
            try:
                self.page.keyboard.press("Escape")
            except Exception:
                pass
            raise BoostyDomError(f"Уровень подписки '{name}' не найден в Boosty")
        self.page.wait_for_timeout(200)
        root_text = str(root.inner_text(timeout=3000) or "")
        if name.casefold() not in root_text.casefold():
            raise BoostyDomError(f"Boosty не подтвердил выбор уровня '{name}'")

    def set_schedule(self, scheduled_at: datetime, *, now: datetime | None = None) -> bool:
        target = parse_boosty_datetime(scheduled_at).replace(second=0, microsecond=0)
        current = (now or datetime.now(target.tzinfo)).replace(second=0, microsecond=0)
        if target <= current + timedelta(minutes=1):
            raise BoostyDomError(
                "Время отложенной публикации уже наступило или слишком близко. "
                "Выберите новую дату: немедленная публикация запрещена."
            )

        root = self.page.locator(BOOSTY_DATE_ROOT_SELECTOR).first
        if not _visible(root):
            raise BoostyDomError("Не найден блок даты публикации")
        toggle = root.get_by_role("button", name=re.compile("СЕЙЧАС", re.IGNORECASE))
        if toggle.count() <= 0:
            toggle = root.locator("button")
        toggle.first.click()
        self.page.wait_for_timeout(250)
        self._select_calendar_date(root, target)
        self._select_calendar_time(root, target)
        apply_button = root.get_by_role("button", name=re.compile("ПРИМЕНИТЬ", re.IGNORECASE))
        if apply_button.count() <= 0:
            apply_button = self.page.get_by_role("button", name=re.compile("ПРИМЕНИТЬ", re.IGNORECASE))
        if apply_button.count() <= 0:
            raise BoostyDomError("Не найдена кнопка 'Применить' в календаре Boosty")
        apply_button.first.click()
        self.page.wait_for_timeout(250)
        return True

    def _select_calendar_date(self, root, target: datetime) -> None:
        for _ in range(48):
            header_text = ""
            label = root.locator(".react-calendar__navigation__label").first
            if _visible(label):
                header_text = str(label.inner_text(timeout=1500) or "").strip().upper()
            desired = f"{_RU_MONTHS_NOMINATIVE[target.month - 1]} {target.year}"
            if desired in header_text:
                break
            direct = root.get_by_role("button", name=russian_calendar_day_pattern(target))
            if direct.count() > 0:
                break
            current_month = None
            match = re.search(r"([А-ЯЁ]+)\s+(\d{4})", header_text)
            if match and match.group(1) in _RU_MONTHS_NOMINATIVE:
                current_month = (int(match.group(2)), _RU_MONTHS_NOMINATIVE.index(match.group(1)) + 1)
            if current_month is None:
                raise BoostyDomError("Не удалось определить месяц календаря Boosty")
            current_key = current_month[0] * 12 + current_month[1]
            target_key = target.year * 12 + target.month
            cls = ".react-calendar__navigation__next-button" if target_key > current_key else ".react-calendar__navigation__prev-button"
            button = root.locator(cls).first
            if not _visible(button):
                raise BoostyDomError("Не найдены стрелки навигации календаря Boosty")
            button.click()
            self.page.wait_for_timeout(120)
        else:
            raise BoostyDomError("Дата публикации слишком далеко для календаря Boosty")

        day = root.get_by_role("button", name=russian_calendar_day_pattern(target))
        if day.count() <= 0:
            day = self.page.get_by_role("button", name=russian_calendar_day_pattern(target))
        if day.count() <= 0:
            raise BoostyDomError(f"Не найден день {target:%d.%m.%Y} в календаре Boosty")
        candidate = next((day.nth(i) for i in range(day.count()) if _visible(day.nth(i))), None)
        if candidate is None:
            raise BoostyDomError(f"День {target:%d.%m.%Y} недоступен в календаре Boosty")
        candidate.click()
        self.page.wait_for_timeout(120)

    def _select_calendar_time(self, root, target: datetime) -> None:
        listboxes = root.locator('[role="listbox"]')
        visible_boxes = [listboxes.nth(i) for i in range(listboxes.count()) if _visible(listboxes.nth(i))]
        if len(visible_boxes) < 2:
            raise BoostyDomError("Не найдены списки часов/минут Boosty")
        self._select_listbox_value(visible_boxes[0], f"{target.hour:02d}")
        self._select_listbox_value(visible_boxes[1], f"{target.minute:02d}")

    def _select_listbox_value(self, listbox, value: str) -> None:
        listbox.click()
        self.page.wait_for_timeout(100)
        for candidate_value in (value, str(int(value))):
            exact = self.page.get_by_text(candidate_value, exact=True)
            for index in range(exact.count() - 1, -1, -1):
                item = exact.nth(index)
                if not _visible(item):
                    continue
                try:
                    item.click()
                    self.page.wait_for_timeout(80)
                    return
                except Exception:
                    continue
        raise BoostyDomError(f"Не удалось выбрать время '{value}'")

    def validate_form(
        self,
        *,
        title: str,
        body: str,
        level_name: str | None = None,
        tag_name: str | None = None,
    ) -> None:
        field = self.page.locator(BOOSTY_TITLE_SELECTOR).first
        if str(field.input_value() or "") != str(title or ""):
            raise BoostyDomError("Заголовок изменился перед публикацией")
        self._verify_editor_body(body)
        self._checkpoint("form_text_validated", blocks=len(normalized_boosty_lines(body)))
        # Tags are optional and were already attempted once. A second lookup
        # here could trigger the old endless scrolling and is not a publish gate.
        if level_name:
            root = self.page.locator(BOOSTY_LEVEL_ROOT_SELECTOR).first
            root_text = str(root.inner_text(timeout=3000) or "")
            if level_name.casefold() not in root_text.casefold():
                raise BoostyDomError("Перед публикацией выбран другой уровень подписки")

    def publish(self, *, scheduled: bool, expected_title: str = "") -> BoostyPublishResult:
        from .manager import canonical_boosty_post_url
        button = self.page.locator(BOOSTY_PUBLISH_BUTTON_SELECTOR).first
        if not _visible(button):
            raise BoostyDomError("Не найдена кнопка публикации Boosty")
        before = str(self.page.url or "")
        self._check_stop_before_submit()
        self._checkpoint("publish_click")
        self.status("Отправляю пост в Boosty…")
        try:
            button.click()
        except Exception as exc:
            # A browser timeout may happen *after* Boosty received the click.
            raise BoostyPublishUncertainError(
                "Нажатие кнопки публикации завершилось неопределённо. "
                "Не повторяйте без проверки Boosty. " + str(exc)
            ) from exc
        deadline = time.monotonic() + 45.0
        while time.monotonic() < deadline:
            time.sleep(0.5)
            page = self._live_page()
            if page is None:
                raise BoostyPublishUncertainError(
                    "Окно Boosty закрылось после отправки. Проверьте запись вручную."
                )
            try:
                current = str(page.url or "")
                if current != before:
                    try:
                        link = canonical_boosty_post_url(current, creator_slug=self.creator_slug)
                    except ValueError:
                        link = ""
                    if link:
                        # A valid /posts/ permalink plus the expected post title is
                        # stronger evidence than an arbitrary URL redirect.
                        if expected_title:
                            text = str(page.locator("body").first.inner_text(timeout=2500) or "")
                            if expected_title.casefold() not in text.casefold():
                                # Hydration may still be in flight; keep waiting.
                                continue
                        self._checkpoint("publish_confirmed", url=link, scheduled=scheduled)
                        return BoostyPublishResult(remote_url=link, scheduled=scheduled)
                alerts = page.locator('[role="alert"]:visible')
                if alerts.count() > 0:
                    errors = [str(msg).strip() for msg in alerts.all_inner_texts() if str(msg).strip()]
                    if errors:
                        raise BoostyPublishUncertainError(
                            "Boosty показал ошибку после нажатия публикации; проверьте наличие поста: "
                            + " | ".join(errors[:3])
                        )
            except BoostyPublishUncertainError:
                raise
            except Exception as exc:
                raise BoostyPublishUncertainError(
                    "Не удалось достоверно проверить пост после отправки: " + str(exc)
                ) from exc
        raise BoostyPublishUncertainError(
            "После нажатия кнопки нет подтверждённой ссылки на пост и заголовка. "
            "Автоповтор запрещён, проверьте пост в Boosty."
        )

    def prepare_post(
        self,
        *,
        title: str,
        body: str,
        tag_name: str,
        access_mode: str,
        level_name: str | None,
        scheduled_at: datetime,
    ) -> bool:
        """Prepare and validate one post in the same order for test and live modes.

        The book body is deliberately the last field entered. Changing access,
        tags, subscription level and date can re-render parts of the form, so
        do those operations before writing a potentially long Editor.js body.
        No remote publish action occurs in this method.
        """
        # 1. Open the new-post form.
        self._checkpoint("open_form")
        self.open_new_post(wait_for_login=False, login_timeout_ms=12_000)
        self._check_stop_before_submit()

        # 2. Enter the title, fitting only the book name when the field is capped.
        self._prepared_title = ""  # Do not reuse an earlier post's title.
        self._checkpoint("title")
        self.status("Boosty: заполняю заголовок поста…")
        effective_title = self.set_title(title) or title
        self._prepared_title = effective_title
        self._check_stop_before_submit()

        # 3. Select the access mode before touching the tag or editor.
        self._checkpoint("access", access_mode=access_mode)
        self.status("Boosty: устанавливаю доступ к посту…")
        self.set_access_mode(access_mode)
        self._check_stop_before_submit()

        # 4. Tag is optional and must not block the rest of the publication.
        self._checkpoint("tag")
        self.status("Boosty: пробую добавить необязательный тег…")
        applied_tag = self.set_optional_tag(tag_name)
        self._check_stop_before_submit()

        # 5. A subscription level is required only for subscription posts.
        if access_mode == "subscribers":
            if not level_name:
                raise ValueError("Для подписчиков не выбран уровень Boosty")
            self._checkpoint("level")
            self.status("Boosty: выбираю уровень подписки…")
            self.set_subscription_level(level_name)
        self._check_stop_before_submit()

        # 6. Configure the deferred publication date.
        self._checkpoint("schedule")
        self.status("Boosty: устанавливаю дату публикации…")
        scheduled = self.set_schedule(scheduled_at)
        self._check_stop_before_submit()

        # 7. Enter the full book text after the other controls are configured.
        self._checkpoint("body")
        self.status(f"Boosty: вставляю текст: {len(body):,} символов…".replace(",", " "))
        self.set_body(body)
        self._check_stop_before_submit()

        # Validate all mandatory fields and paragraph boundaries before step 8.
        self._checkpoint("validate")
        self.status("Boosty: проверяю заголовок, абзацы и подписку…")
        self.validate_form(
            title=effective_title,
            body=body,
            level_name=level_name if access_mode == "subscribers" else None,
            tag_name=applied_tag,
        )
        self._check_stop_before_submit()
        return scheduled

    def publish_post(
        self,
        *,
        title: str,
        body: str,
        tag_name: str,
        access_mode: str,
        level_name: str | None,
        scheduled_at: datetime,
    ) -> BoostyPublishResult:
        scheduled = self.prepare_post(
            title=title,
            body=body,
            tag_name=tag_name,
            access_mode=access_mode,
            level_name=level_name,
            scheduled_at=scheduled_at,
        )
        # 8. Click Publish only after the complete form has been validated.
        # Post confirmation must use the actual title shown in Boosty's form,
        # not the original title that the site might have rejected/truncated.
        return self.publish(
            scheduled=scheduled, expected_title=getattr(self, "_prepared_title", "") or title
        )


__all__ = [
    "BOOSTY_BASE_URL",
    "BOOSTY_TITLE_SELECTOR",
    "BOOSTY_EDITOR_ROOT_SELECTOR",
    "BOOSTY_EDITOR_JS_SELECTOR",
    "BOOSTY_ACCESS_ROOT_SELECTOR",
    "BOOSTY_LEVEL_ROOT_SELECTOR",
    "BOOSTY_PUBLISH_BUTTON_SELECTOR",
    "BOOSTY_DATE_ROOT_SELECTOR",
    "BOOSTY_TAG_INPUT_SELECTOR",
    "BoostyBrowserError",
    "BoostyAuthRequiredError",
    "BoostyDomError",
    "BoostyPublishUncertainError",
    "BoostyCancelledBeforePublish",
    "normalized_boosty_lines",
    "editor_lines_match",
    "BoostyPublishResult",
    "BoostyWebClient",
    "boosty_browser_owner_id",
    "boosty_tag_from_post_title",
    "boosty_title_for_limit",
    "default_boosty_profile_dir",
    "parse_boosty_datetime",
    "parse_subscription_level_text",
    "russian_calendar_day_pattern",
]
