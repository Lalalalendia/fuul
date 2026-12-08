from __future__ import annotations

from full_cycle_app.common.performance import profiled_page_goto

def _perf_goto(page, url, *args, **kwargs):
    return profiled_page_goto(page, url, *args, operation="publisher.publish", **kwargs)

import re
import time
from pathlib import Path
from threading import Event
from typing import Dict

from PyQt6.QtCore import QThread, pyqtSignal

from full_cycle_app.rulate.constants import BASE_URL
from full_cycle_app.browser.profiles import (
    ProfileInUseError,
    get_profile_busy_user_message,
    get_profile_lock_path,
    get_shared_profile_dir,
)
from full_cycle_app.common.utils import log_msg
from full_cycle_app.publishing.content import text_to_html
from full_cycle_app.publishing.pacing import spread_publish_deadline
from full_cycle_app.advertising.block import build_ad_block
from full_cycle_app.advertising.fragment import append_ad_fragment
from full_cycle_app.browser.runtime import managed_chrome_profile as managed_browser_profile
from full_cycle_app.browser.sessions import (
    ManualChromeLease,
    ManualChromeSessionBusyError,
    ManualChromeSessionRegistry,
)
from full_cycle_app.rulate.book_snapshot import collect_rulate_book_page_snapshot
from full_cycle_app.rulate.statistics import collect_rulate_stats_snapshot

try:
    from playwright.sync_api import sync_playwright
except Exception:  # pragma: no cover
    sync_playwright = None


def blog(msg: str) -> None:
    # Пишет uploader diagnostics тем же l2 logger, что existing uploader.
    log_msg(msg)


def pw_js_click(locator, *, timeout: int = 25_000) -> None:
    # Кликает locator через DOM evaluate после existing attached-wait.
    locator.first.wait_for(state="attached", timeout=timeout)
    locator.first.evaluate("(el) => el.click()")


def pw_scroll_center(locator) -> None:
    # Центрирует existing locator перед DOM click.
    locator.first.evaluate("(el) => el.scrollIntoView({block:'center', inline:'nearest'})")



class LoginWorker(QThread):
    status = pyqtSignal(str, bool)
    done = pyqtSignal(bool)
    expires_soon = pyqtSignal(int)
    automation_close_requested = pyqtSignal()

    DEFAULT_TTL_SECONDS = 15 * 60

    def __init__(self, *, profile_dir: Path, account_id: int, login: str, ttl_seconds: int = DEFAULT_TTL_SECONDS):
        # Инициализирует ручную авторизацию shared Chrome profile с ограниченным TTL.
        super().__init__()
        self.profile_dir = Path(profile_dir)
        self.account_id = int(account_id)
        self.login = str(login or "")
        self._lease = ManualChromeLease(ttl_seconds=ttl_seconds)
        self._stop_event = Event()
        self._closed_event = Event()
        self._automation_decision_event = Event()
        self._automation_close_approved = False
        self._stop_reason = ""

    def _is_logged_in(self, page) -> bool:
        # Проверяет existing login marker по ссылке logout/тексту «Выйти».
        try:
            return page.locator("a[href*='logout'], a:has-text('Выйти')").count() > 0
        except Exception:
            return False

    def extend_session(self, seconds: int | None = None) -> None:
        # Продлевает окно ручной авторизации без перезапуска профиля.
        self._lease.extend(seconds)

    def request_close_for_automation(self, reason: str = "automation") -> bool:
        # Запрашивает у UI подтверждение перед освобождением профиля для automation.
        if self._stop_event.is_set():
            return True
        if str(reason or "") != "automation":
            self.stop(reason)
            return True
        self._automation_decision_event.clear()
        self._automation_close_approved = False
        self.automation_close_requested.emit()
        if not self._automation_decision_event.wait(60.0):
            return False
        if not self._automation_close_approved:
            return False
        self.stop("automation")
        return True

    def resolve_automation_close(self, approved: bool) -> None:
        # Передаёт ожидающему automation-thread решение пользователя.
        self._automation_close_approved = bool(approved)
        self._automation_decision_event.set()

    def run(self) -> None:
        # Открывает ручную авторизацию максимум на 15 минут и гарантированно освобождает профиль.
        if sync_playwright is None:
            self.status.emit("❌ Playwright не доступен.", False)
            self.done.emit(False)
            return
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        token = None
        try:
            token = ManualChromeSessionRegistry.register(
                self.account_id,
                "авторизация",
                self.request_close_for_automation,
                self._closed_event,
            )
            if self._stop_event.is_set():
                return
            self.status.emit(f"🧩 Профиль: {self.profile_dir}", True)
            self.status.emit("🌐 Открываю Chrome. Войдите в аккаунт вручную…", False)
            with managed_browser_profile(
                self.profile_dir,
                self.account_id,
                headless=False,
                preempt_manual=False,
            ) as (ctx, page):
                page.set_default_timeout(60_000)
                _perf_goto(page, BASE_URL + "/", wait_until="domcontentloaded")
                if self._is_logged_in(page):
                    self.status.emit("✅ Уже авторизован (профиль готов).", True)
                    self.done.emit(True)
                    return
                self.status.emit("⏳ Жду входа. Chrome автоматически закроется через 15 минут.", False)
                while not self._stop_event.wait(0.6):
                    try:
                        if page.is_closed() or not ctx.pages:
                            self.status.emit("⏹ Chrome авторизации закрыт пользователем.", False)
                            self.done.emit(False)
                            return
                    except Exception:
                        self.status.emit("⏹ Chrome авторизации закрыт пользователем.", False)
                        self.done.emit(False)
                        return
                    if self._is_logged_in(page):
                        self.status.emit("✅ Вход подтверждён. Профиль сохранён.", True)
                        self.done.emit(True)
                        return
                    remaining = self._lease.remaining_seconds()
                    if remaining <= 0:
                        self.status.emit("⏹ Chrome авторизации закрыт по таймеру 15 минут.", False)
                        self.done.emit(False)
                        return
                    warning = self._lease.take_expiry_warning()
                    if warning is not None:
                        self.expires_soon.emit(warning)
                message = "⏹ Chrome авторизации закрыт для запуска автоматизации." if self._stop_reason == "automation" else "⏹ Авторизация остановлена."
                self.status.emit(message, False)
                self.done.emit(False)
        except ManualChromeSessionBusyError as exc:
            self.status.emit(f"⛔ {exc}", False)
            self.done.emit(False)
        except ProfileInUseError as exc:
            msg = get_profile_busy_user_message()
            lock_path = get_profile_lock_path(self.profile_dir)
            self.status.emit(f"⛔ {msg}", False)
            log_msg(f"[LOGIN] profile busy account_id={self.account_id} login='{self.login}' lock={lock_path} err={exc}")
            self.done.emit(False)
        except Exception as exc:
            self.status.emit(f"❌ Ошибка авторизации: {exc}", False)
            self.done.emit(False)
        finally:
            self._closed_event.set()
            if token is not None:
                ManualChromeSessionRegistry.unregister(self.account_id, token)

    def stop(self, reason: str = "user") -> None:
        # Останавливает ручную авторизацию и передаёт cleanup управляемому Chrome-контексту.
        blog("[AUTH] stop() called")
        self._stop_reason = str(reason or "user")
        self._stop_event.set()


class VisualChapterUploadWorker(QThread):
    status_signal = pyqtSignal(str, bool)
    progress_signal = pyqtSignal(int)
    chapter_created = pyqtSignal(int, int)
    chapter_published = pyqtSignal(int, int)
    chapter_failed = pyqtSignal(int, str)
    chapter_ad_saved = pyqtSignal(object)
    chapter_ad_failed = pyqtSignal(object)
    ad_pool_covers_refreshed = pyqtSignal(object)
    cover_found = pyqtSignal(str)

    def __init__(
        self,
        account: Dict,
        book_db_id: int,
        book_id_site: int,
        filepath: str,
        publish: bool,
        visible: bool,
        post_open: bool,
        subscription: bool,
        db,
        delay_sec: float,
        *,
        spread_duration_sec: float = 0.0,
        chapters: list[dict] | None = None,
        ad_pool: list[dict] | None = None,
        ads_free: bool = True,
        ads_paid: bool = False,
        stats_needs_full_history: bool = False,
    ):
        # Инициализирует existing visual uploader с optional in-memory chapter override.
        super().__init__()
        self.account = account
        self.book_db_id = book_db_id
        self.book_id_site = book_id_site
        self.filepath = filepath
        self.publish = publish
        self.visible = visible
        self.default_is_delayed = bool(post_open)
        self.default_is_paid = bool(subscription)
        self.is_delayed = self.default_is_delayed
        self.is_paid = self.default_is_paid
        self.db = db
        self.delay_sec = max(0.0, float(delay_sec))
        self.spread_duration_sec = max(0.0, float(spread_duration_sec))
        self._stop_event = Event()
        self.is_running = True
        self._chapters_override = chapters
        self._ad_pool = [dict(item) for item in (ad_pool or []) if isinstance(item, dict)]
        self._ads_free = bool(ads_free)
        self._ads_paid = bool(ads_paid)
        self._stats_needs_full_history = bool(stats_needs_full_history)
        # Final book-page snapshot collected after the upload queue finishes.
        # PublisherController persists it after the QThread terminates so the
        # freshly assigned delayed-publication dates become immediately visible
        # in rulate_chapters/project buffer statistics without a manual TOC sync.
        self.final_book_snapshot: dict | None = None
        self.final_stats_snapshot: dict | None = None
        self.final_stats_error = ""
        account_id = int(self.account.get("id") or 0)
        login = str(self.account.get("login") or "")
        self.profile_path = get_shared_profile_dir(account_id, login=login)
        self.profile_path.mkdir(parents=True, exist_ok=True)
        blog(f"[UPLOAD] selected profile_dir=SHARED profile={self.profile_path}")

    def stop(self) -> None:
        # Пробуждает даже многчасовое ожидание; Chrome закрывается только при выходе из worker.
        self.is_running = False
        self._stop_event.set()

    def _wait_for_publish_slot(self, seconds: float, *, chapter_index: int) -> bool:
        # Ожидание внутри managed_browser_profile: открытый Chrome не пересоздаётся.
        if seconds > 0:
            self.status_signal.emit(
                f"⏳ Глава #{chapter_index}: ожидание {seconds / 60.0:.1f} мин до следующей публикации; "
                "Chrome остаётся открытым",
                False,
            )
        return not self._stop_event.wait(max(0.0, seconds)) and self.is_running

    def _ensure_running(self) -> None:
        # Прерывает post-publish fragment step, если пользователь уже запросил cooperative stop.
        if not self.is_running:
            raise RuntimeError("Выкладка остановлена пользователем")

    def run(self) -> None:
        # Выполняет existing create-chapter → visual CKEditor → save → verify flow без изменения селекторов и ожиданий.
        account_id = int(self.account.get("id") or 0)
        login = str(self.account.get("login") or "")
        try:
            with managed_browser_profile(self.profile_path, account_id, headless=False) as (ctx, page):
                page.set_default_timeout(60000)

                def wait_logged_in() -> None:
                    # Проверяет авторизацию перед публикацией и при необходимости ждёт ручного входа.
                    self.status_signal.emit("Проверка входа...", False)
                    _perf_goto(page, f"{BASE_URL}/book/{self.book_id_site}", wait_until="domcontentloaded")
                    if page.locator("a[href*='logout'], a:has-text('Выйти')").count() > 0:
                        try:
                            snapshot = collect_rulate_book_page_snapshot(page)
                            cover = str(snapshot.get("coverUrl") or "").strip()
                            if cover:
                                self.cover_found.emit(cover)
                        except Exception:
                            pass
                        return
                    self.status_signal.emit("⛔️ Не авторизован! Войдите вручную.", False)
                    while self.is_running:
                        if page.locator("a[href*='logout'], a:has-text('Выйти')").count() > 0:
                            ctx.storage_state(path=self.profile_path / "state.json")
                            try:
                                _perf_goto(page, f"{BASE_URL}/book/{self.book_id_site}", wait_until="domcontentloaded")
                                snapshot = collect_rulate_book_page_snapshot(page)
                                cover = str(snapshot.get("coverUrl") or "").strip()
                                if cover:
                                    self.cover_found.emit(cover)
                            except Exception:
                                pass
                            return
                        self.msleep(1000)

                def open_edit() -> None:
                    # Открывает только existing кнопку «Редактировать перевод» и включает визуальный редактор при необходимости.
                    selectors = [
                        "div.tools > a.edit[title='Редактировать перевод']",
                        "div.tools > a.edit[title*='Редактировать перевод']",
                    ]
                    edit_btn = None
                    for selector in selectors:
                        loc = page.locator(selector).first
                        try:
                            if loc.count() > 0 and loc.is_visible():
                                edit_btn = loc
                                break
                        except Exception:
                            pass
                    if edit_btn is None:
                        raise RuntimeError("Не найдена видимая кнопка 'Редактировать перевод'")
                    pw_scroll_center(edit_btn)
                    edit_btn.evaluate("(el) => el.click()")
                    page.wait_for_timeout(500)
                    on_btn = page.locator("input[name='onEditor']").first
                    try:
                        on_visible = on_btn.count() > 0 and on_btn.is_visible()
                    except Exception:
                        on_visible = False
                    if on_visible:
                        self.status_signal.emit("🛠 Включаю визуальный редактор...", False)
                        pw_scroll_center(on_btn)
                        try:
                            with page.expect_navigation(timeout=15000):
                                on_btn.evaluate("(el) => el.click()")
                        except Exception:
                            page.wait_for_timeout(2000)
                        self.status_signal.emit("🔄 Возвращаюсь во фрагмент...", False)
                        edit_btn = None
                        for selector in selectors:
                            loc = page.locator(selector).first
                            try:
                                if loc.count() > 0 and loc.is_visible():
                                    edit_btn = loc
                                    break
                            except Exception:
                                pass
                        if edit_btn is None:
                            raise RuntimeError("После включения редактора не найдена кнопка 'Редактировать перевод'")
                        pw_scroll_center(edit_btn)
                        edit_btn.evaluate("(el) => el.click()")
                    page.wait_for_selector(".cke_wysiwyg_frame", state="visible", timeout=25000)

                def insert_text_and_save(html_text: str, attempt: int) -> None:
                    # Вставляет HTML в existing CKEditor и нажимает тот же #sendTranslate.
                    self.status_signal.emit(f"📝 Вставка текста (попытка {attempt})", False)
                    page.wait_for_selector(".cke_wysiwyg_frame", state="visible", timeout=25000)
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
                    send_btn.wait_for(state="visible", timeout=25000)
                    pw_js_click(send_btn)

                def wait_text_saved() -> bool:
                    # Проверяет existing DOM-признак реально сохранённого непустого текста.
                    try:
                        page.wait_for_timeout(400)
                        page.wait_for_function(
                            """() => {
                                const nodes = document.querySelectorAll("td.t > div > div.text");
                                if (!nodes.length) return false;
                                for (const el of nodes) {
                                    const txt = (el.textContent || "").replace(/\\s+/g, " ").trim();
                                    if (!txt) continue;
                                    if (txt === "a") continue;
                                    if (txt.length > 20) return true;
                                }
                                return false;
                            }""",
                            timeout=5000,
                        )
                        return True
                    except Exception:
                        return False

                def create_chapter(title: str) -> int:
                    # Создаёт новую Rulate-главу через тот же existing multi-step form.
                    _perf_goto(page, 
                        f"{BASE_URL}/book/{self.book_id_site}/0/edit",
                        wait_until="commit",
                        timeout=25000,
                    )
                    page.locator("#Chapter_title").fill(str(title or ""))
                    page.locator("#Chapter_status").select_option("3")
                    if self.is_paid:
                        cb = page.locator("input[id^='subscription_']")
                        if cb.count() > 0 and not cb.is_checked():
                            cb.click(force=True)
                    if self.is_delayed:
                        cb = page.locator("input[id^='post_open_']")
                        if cb.count() > 0 and not cb.is_checked():
                            cb.click(force=True)
                    btn = page.locator("button[name='yt0']")
                    if btn.is_visible():
                        btn.click()
                    else:
                        page.locator("button[type='submit']").click()
                    page.wait_for_selector("#TextSource_text", state="visible")
                    page.evaluate(
                        """() => {
                            const el = document.getElementById('TextSource_text');
                            el.value = 'a';
                            el.dispatchEvent(new Event('input',{bubbles:true}));
                            el.dispatchEvent(new Event('change',{bubbles:true}));
                        }"""
                    )
                    page.locator("button:has-text('Далее')").click()
                    page.wait_for_selector("#set_translate", state="attached")
                    page.evaluate(
                        """() => {
                            const el = document.getElementById('set_translate');
                            if (el && !el.checked) el.click();
                        }"""
                    )
                    page.locator("button.btn.save").click()
                    page.wait_for_url(re.compile(r".*/book/\d+/\d+.*"))
                    match = re.search(rf"/book/{self.book_id_site}/(\d+)", page.url)
                    return int(match.group(1)) if match else 0

                def open_existing_chapter(chapter_id: int) -> None:
                    # Возвращается к уже созданной Rulate-главе перед retry/resume.
                    # Повторная попытка обязана редактировать этот ID, а не снова
                    # вызывать create_chapter(), иначе на сайте появляется дубль.
                    rid = int(chapter_id or 0)
                    if rid <= 0:
                        raise RuntimeError("Некорректный Rulate ID для повторной выкладки")
                    _perf_goto(
                        page,
                        f"{BASE_URL}/book/{self.book_id_site}/{rid}",
                        wait_until="domcontentloaded",
                        timeout=25_000,
                    )
                    expected = f"/book/{self.book_id_site}/{rid}"
                    if expected not in str(page.url or ""):
                        raise RuntimeError(f"Не удалось открыть созданную Rulate-главу ID={rid}")

                def publish_one_chapter(ch: dict, local_attempt: int) -> int:
                    # Создаёт remote chapter ровно один раз; retry продолжает edit/save
                    # по сохранённому Rulate ID даже если задача ушла в конец очереди.
                    num = ch.get("num")
                    title = ch.get("title")
                    text = ch.get("text")
                    # Условия публикации теперь могут задаваться точечно для каждой главы.
                    # Глобальные флаги карточки остаются fallback/default для старых вызовов.
                    self.is_paid = bool(ch.get("is_paid", self.default_is_paid))
                    self.is_delayed = bool(ch.get("is_delayed", self.default_is_delayed))
                    self.status_signal.emit(f"⏳ Глава #{num}", False)
                    existing_chapter_id = int(
                        ch.get("_remote_chapter_id") or ch.get("rulate_chapter_id") or 0
                    )
                    if existing_chapter_id > 0:
                        chapter_id = existing_chapter_id
                        self.status_signal.emit(
                            f"♻️ Переиспользую созданную главу ID={chapter_id}", False
                        )
                        open_existing_chapter(chapter_id)
                    else:
                        chapter_id = create_chapter(title)
                        if int(chapter_id or 0) <= 0:
                            raise RuntimeError("Rulate создал главу, но её ID не удалось определить")
                        # Сохраняем ID в самом элементе очереди ДО любого edit/save шага.
                        # Поэтому даже исключение ниже и перенос задачи в конец очереди
                        # не могут привести к повторному create_chapter().
                        ch["_remote_chapter_id"] = int(chapter_id)
                        ch["rulate_chapter_id"] = int(chapter_id)
                        self.chapter_created.emit(int(num or 0), int(chapter_id))
                        self.status_signal.emit(f"Глава создана ID={chapter_id}", False)
                    open_edit()
                    html_text = str(ch.get("html") or "").strip() or text_to_html(str(text or ""))
                    insert_text_and_save(html_text, 1)
                    saved = wait_text_saved()
                    if not saved:
                        self.status_signal.emit("⚠️ Текст не появился. Retry...", False)
                        open_edit()
                        insert_text_and_save(html_text, 2)
                        saved = wait_text_saved()
                    if not saved:
                        raise RuntimeError("Текст главы не появился")
                    ads_enabled = self._ads_paid if self.is_paid else self._ads_free
                    if ads_enabled:
                        chapter_url = f"{BASE_URL}/book/{self.book_id_site}/{int(chapter_id or 0)}"
                        ad_html, chosen = build_ad_block(self._ad_pool, seed_text=chapter_url, limit=4)
                        if ad_html:
                            try:
                                self.status_signal.emit(
                                    f"📣 Реклама: создаю второй fragment | проектов={len(chosen)}", False
                                )
                                append_ad_fragment(page, ad_html, ensure_running=self._ensure_running)
                                self.chapter_ad_saved.emit({
                                    "chapter_index": int(ch.get("num") or 0),
                                    "rulate_chapter_id": int(chapter_id or 0),
                                    "chapter_url": chapter_url,
                                    "ad_html": ad_html,
                                    "chosen_projects": [dict(item) for item in chosen],
                                    "action": "create",
                                })
                                self.status_signal.emit("✅ Рекламный второй fragment сохранён", True)
                            except Exception as ad_exc:
                                # Реклама — отдельный post-publish шаг: её сбой не должен создавать дубль уже
                                # успешно опубликованной главы. Глава попадёт в durable needs_regen.
                                self.chapter_ad_failed.emit({
                                    "chapter_index": int(ch.get("num") or 0),
                                    "rulate_chapter_id": int(chapter_id or 0),
                                    "chapter_url": chapter_url,
                                    "error": str(ad_exc),
                                })
                                self.status_signal.emit(
                                    f"⚠️ Глава опубликована, но реклама не сохранена: {ad_exc}", False
                                )
                        else:
                            self.status_signal.emit("⚠️ Реклама пропущена: нет других проектов в пуле", False)
                    return chapter_id

                wait_logged_in()
                if self._ad_pool:
                    self.status_signal.emit(
                        f"📣 Рекламный пул готов из локальной БД: {len(self._ad_pool)} проектов", True
                    )
                chapters = self._chapters_override if isinstance(self._chapters_override, list) else []
                if not chapters:
                    self.status_signal.emit("⚠️ Нет глав для загрузки", False)
                    self.progress_signal.emit(100)
                    return
                max_queue_retries = 1
                queue: list[dict] = []
                for slot, src in enumerate(chapters):
                    item = dict(src)
                    item["_attempt"] = 0
                    item["_publish_slot"] = slot
                    queue.append(item)
                initial_total = len(queue)
                schedule_started = time.monotonic()
                if self.spread_duration_sec > 0:
                    self.status_signal.emit(
                        f"🕒 Распределённая выкладка: {initial_total} глав за "
                        f"{self.spread_duration_sec / 3600.0:g} ч; Chrome открыт до завершения/остановки",
                        False,
                    )
                done_count = 0
                ok_count = 0
                fail_count = 0
                while queue:
                    if not self.is_running:
                        break
                    ch = queue.pop(0)
                    attempt = int(ch.get("_attempt") or 0)
                    num = int(ch.get("num") or 0)
                    title = ch.get("title")
                    # Расписание привязано к началу сессии, а не к длительности предыдущих загрузок.
                    # Первая попытка каждой главы получает собственный слот; ретраи не задерживают слот заново.
                    if self.spread_duration_sec > 0 and attempt == 0:
                        due = spread_publish_deadline(
                            schedule_started, int(ch["_publish_slot"]), initial_total,
                            self.spread_duration_sec,
                        )
                        if not self._wait_for_publish_slot(due - time.monotonic(), chapter_index=num):
                            break
                    if not self.is_running:
                        break
                    try:
                        if attempt > 0:
                            self.status_signal.emit(
                                f"🔁 Повтор {attempt}/{max_queue_retries}: глава #{num} {title}",
                                False,
                            )
                        chapter_id = publish_one_chapter(ch, attempt)
                        ok_count += 1
                        done_count += 1
                        self.chapter_published.emit(num, int(chapter_id or 0))
                        self.status_signal.emit(f"✅ Готово #{num} {title}", True)
                        self.progress_signal.emit(int(done_count * 100 / max(1, initial_total)))
                        if self.spread_duration_sec <= 0 and self.delay_sec > 0 and queue:
                            if not self._wait_for_publish_slot(self.delay_sec, chapter_index=num):
                                break
                    except Exception as exc:
                        err_text = str(exc)
                        if attempt < max_queue_retries and self.is_running:
                            ch["_attempt"] = attempt + 1
                            queue.append(ch)
                            self.status_signal.emit(f"⚠️ Ошибка на главе #{num}: {err_text}", False)
                            self.status_signal.emit(
                                f"🔁 Добавляю в конец очереди: глава #{num}, попытка {ch['_attempt']}/{max_queue_retries}",
                                False,
                            )
                            continue
                        fail_count += 1
                        done_count += 1
                        self.chapter_failed.emit(num, err_text)
                        self.status_signal.emit(f"❌ Ошибка на главе #{num}: {err_text}", False)
                        self.progress_signal.emit(int(done_count * 100 / max(1, initial_total)))
                        if self.spread_duration_sec <= 0 and self.delay_sec > 0 and queue:
                            if not self._wait_for_publish_slot(self.delay_sec, chapter_index=num):
                                break
                if not self.is_running:
                    self.status_signal.emit(
                        f"⏹ Остановлено. Успешно: {ok_count}, ошибок: {fail_count}, всего обработано: {done_count}/{initial_total}",
                        False,
                    )
                    return

                # Rulate assigns/displays delayed-publication metadata on the
                # book TOC, not on the chapter editor page.  After the whole
                # publish queue is done, return to the book page once and take
                # the same reusable snapshot as the normal Rulate TOC sync.
                # This keeps scheduled_at/scheduled_text and delayed-buffer
                # counters in sync immediately after publication.
                if ok_count > 0:
                    try:
                        self.status_signal.emit("📚 Возвращаюсь в оглавление Rulate…", False)
                        _perf_goto(page, 
                            f"{BASE_URL}/book/{self.book_id_site}",
                            wait_until="domcontentloaded",
                            timeout=25_000,
                        )
                        try:
                            page.wait_for_selector("tr.chapter_row", state="attached", timeout=10_000)
                        except Exception:
                            # A valid book page can temporarily have no visible
                            # chapter rows; collect_rulate_book_page_snapshot()
                            # still verifies the page using book-level markers.
                            pass
                        page.wait_for_timeout(350)
                        snapshot = collect_rulate_book_page_snapshot(page)
                        if bool(snapshot.get("bookDetected")):
                            self.final_book_snapshot = dict(snapshot)
                            self.status_signal.emit(
                                f"📸 Снимок оглавления получен: {len(snapshot.get('items') or [])} глав",
                                True,
                            )
                            cover = str(snapshot.get("coverUrl") or "").strip()
                            if cover:
                                self.cover_found.emit(cover)
                        else:
                            self.status_signal.emit(
                                "⚠️ После выкладки страница книги открылась, но оглавление не распознано",
                                False,
                            )
                    except Exception as snapshot_exc:
                        # Post-publish TOC refresh is auxiliary.  A chapter that
                        # was already saved on Rulate must never become failed
                        # merely because the final snapshot could not be read.
                        self.status_signal.emit(
                            f"⚠️ Не удалось обновить оглавление после выкладки: {snapshot_exc}",
                            False,
                        )

                    try:
                        self.status_signal.emit("📊 Перехожу в статистику книги Rulate…", False)
                        stats_snapshot = collect_rulate_stats_snapshot(
                            page,
                            self.book_id_site,
                            needs_full_history=self._stats_needs_full_history,
                            force_full_history=False,
                        )
                        self.final_stats_snapshot = dict(stats_snapshot)
                        row_count = len(stats_snapshot.get("rows") or [])
                        period = str(stats_snapshot.get("period_label") or "")
                        self.status_signal.emit(
                            f"📊 Статистика собрана: строк={row_count} | период={period or '—'}",
                            True,
                        )
                    except Exception as stats_exc:
                        self.final_stats_error = str(stats_exc).strip() or stats_exc.__class__.__name__
                        self.status_signal.emit(
                            f"⚠️ Не удалось собрать статистику после выкладки: {self.final_stats_error}",
                            False,
                        )

                self.progress_signal.emit(100)
                if fail_count > 0:
                    self.status_signal.emit(
                        f"⚠️ Загрузка завершена. Успешно: {ok_count}, ошибок: {fail_count}, всего: {initial_total}",
                        False,
                    )
                else:
                    self.status_signal.emit(f"✅ Загрузка завершена. Успешно: {ok_count}/{initial_total}", True)
        except ProfileInUseError as exc:
            msg = get_profile_busy_user_message()
            self.status_signal.emit(f"⛔ {msg}", False)
            blog(f"[UPLOAD] profile busy account_id={account_id} login='{login}' err={exc}")
        except Exception as exc:
            self.status_signal.emit(f"❌ Критическая ошибка загрузки: {exc}", False)
            blog(f"[UPLOAD] failed: {exc}")
