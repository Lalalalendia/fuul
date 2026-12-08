from __future__ import annotations
import re
import time
import traceback
from pathlib import Path
from urllib.parse import urljoin

import requests
from lxml import html as lxml_html
from PyQt6.QtCore import QObject, pyqtSignal, pyqtSlot

from .service import (
    extract_domain,
    extract_external_book_id,
    normalize_cn_title,
    normalize_tag_text,
    parse_book_page,
    parse_china_text_continuous, # <--- Добавляем импорт
)
from .repository import ChineseProjectsDatabase
from .china_manager_exact import parse_china_text_china_manager_exact
from full_cycle_app.sources.parsers.engine import SiteSelectors, parse_book_from_entries
from full_cycle_app.sources.parsers.site_runtime import get_site_runtime


class ManagerExternalChromeSession:
    """
    Локальная версия external chrome для менеджера китайских проектов.

    Отличия от общего ExternalChromeSession:
    - стартует свернутым
    - не вылезает активно на передний план
    - логика изолирована от общего парсера
    """

    def __init__(
        self,
        *,
        chrome_exe: str,
        user_data_dir: str,
        start_url: str = "about:blank",
        keep_browser_open: bool = False,
    ):
        self.chrome_exe = str(chrome_exe or "").strip()
        self.user_data_dir = str(user_data_dir or "").strip()
        self.start_url = str(start_url or "about:blank").strip() or "about:blank"
        self.keep_browser_open = bool(keep_browser_open)

        self._chrome_proc = None
        self._p = None
        self._browser = None
        self._ctx = None
        self._page = None
        self._cdp_port = 0
        self._started = False

    @property
    def page(self):
        return self._page

    def _pick_best_page(self, expected_url: str = ""):
        if self._ctx is None:
            return None

        pages = list(self._ctx.pages or [])
        if not pages:
            return None

        expected_url = str(expected_url or "").strip()

        if expected_url:
            for p in reversed(pages):
                try:
                    if (p.url or "").strip() == expected_url:
                        return p
                except Exception:
                    pass

            for p in reversed(pages):
                try:
                    if expected_url in (p.url or ""):
                        return p
                except Exception:
                    pass

        for p in reversed(pages):
            try:
                u = (p.url or "").strip().lower()
            except Exception:
                u = ""
            if u and not u.startswith("chrome://") and not u.startswith("devtools://"):
                return p

        return pages[-1]

    def _pick_free_tcp_port(self) -> int:
        import socket

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            s.listen(1)
            return int(s.getsockname()[1])

    def _wait_cdp_http_ready(self, port: int, timeout_sec: float = 25.0):
        import requests
        import time

        deadline = time.time() + max(1.0, float(timeout_sec or 25.0))
        last_err = None

        while time.time() < deadline:
            try:
                r = requests.get(f"http://127.0.0.1:{port}/json/version", timeout=1.5)
                if r.ok:
                    return
            except Exception as e:
                last_err = e
            time.sleep(0.2)

        raise RuntimeError(f"CDP порт не поднялся: {port} | last_err={last_err}")

    def start(self, ui_log_fn=None):
        from pathlib import Path
        import os
        import subprocess
        import time
        from playwright.sync_api import sync_playwright

        ui_log_fn = ui_log_fn or (lambda x: None)

        if self._started and self._ctx and self._page and not self._page.is_closed():
            return

        if not self.chrome_exe or not os.path.isfile(self.chrome_exe):
            raise RuntimeError(f"Не найден chrome.exe: {self.chrome_exe!r}")

        Path(self.user_data_dir).mkdir(parents=True, exist_ok=True)

        started_ok = False

        try:
            self._cdp_port = self._pick_free_tcp_port()

            args = [
                self.chrome_exe,
                f"--user-data-dir={self.user_data_dir}",
                "--profile-directory=Default",
                f"--remote-debugging-port={self._cdp_port}",
                "--remote-allow-origins=*",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-session-crashed-bubble",
                "--disable-search-engine-choice-screen",
                "--disable-features=OptimizationGuideModelDownloading,OptimizationHintsFetching,OptimizationTargetPrediction",
                "--new-window",
                self.start_url,
            ]

            self._log if hasattr(self, "_log") else None

            print(
                f"[CHINA_TEXT] launch manager chrome visible | "
                f"port={self._cdp_port} | profile={self.user_data_dir}",
                flush=True,
            )
            ui_log_fn(
                f"[CHINA_TEXT] launch manager chrome visible | "
                f"port={self._cdp_port} | profile={self.user_data_dir}"
            )

            popen_kwargs = {
                "args": args,
                "close_fds": True,
            }

            if os.name == "nt":
                popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

            self._chrome_proc = subprocess.Popen(**popen_kwargs)

            self._wait_cdp_http_ready(self._cdp_port, timeout_sec=25)

            self._p = sync_playwright().start()
            self._browser = self._p.chromium.connect_over_cdp(
                f"http://127.0.0.1:{self._cdp_port}"
            )

            deadline = time.time() + 10
            while time.time() < deadline:
                contexts = list(self._browser.contexts)
                if contexts:
                    self._ctx = contexts[0]
                    break
                time.sleep(0.2)

            if self._ctx is None:
                raise RuntimeError("Не удалось получить browser context у manager chrome по CDP")

            self._page = self._pick_best_page(expected_url=self.start_url)
            if self._page is None or self._page.is_closed():
                self._page = self._ctx.new_page()
                self._page.goto(self.start_url, wait_until="domcontentloaded", timeout=30000)

            try:
                self._page.set_default_timeout(60_000)
            except Exception:
                pass

            started_ok = True
            self._started = True

        finally:
            if not started_ok:
                self.close()

    def goto_get_html_wait(
        self,
        page_url: str,
        ui_log_fn,
        wait_css_list,
        timeout_sec: int = 90,
        abort_event=None,
        abort_cb=None,
    ) -> str:
        import time

        if self._page is None or self._page.is_closed():
            raise RuntimeError("Manager external chrome page is not ready")

        page = self._page
        ui_log_fn = ui_log_fn or (lambda x: None)

        def _is_aborted() -> bool:
            try:
                if abort_event is not None and abort_event.is_set():
                    return True
            except Exception:
                pass
            try:
                return bool(abort_cb and abort_cb())
            except Exception:
                return False

        page.goto(page_url, wait_until="domcontentloaded", timeout=max(10, int(timeout_sec)) * 1000)

        started = time.time()
        wait_css = [str(x).strip() for x in (wait_css_list or []) if str(x).strip()]

        while time.time() - started < max(5, int(timeout_sec)):
            if _is_aborted():
                raise RuntimeError("aborted")

            try:
                html_now = page.content() or ""
            except Exception:
                html_now = ""

            selector_ready = False
            for css in wait_css:
                try:
                    loc = page.locator(css).first
                    if loc.count() > 0 and loc.is_visible():
                        selector_ready = True
                        break
                except Exception:
                    continue

            if selector_ready:
                try:
                    page.wait_for_timeout(500)
                except Exception:
                    pass
                return page.content()

            try:
                page.wait_for_timeout(300)
            except Exception:
                time.sleep(0.3)

        ui_log_fn(f"[CHINA_TEXT] wait timeout {timeout_sec}s | url={page_url}")
        return page.content()

    def close(self):
        self._started = False

        page = self._page
        self._page = None
        try:
            if page is not None and not page.is_closed():
                page.close()
        except Exception:
            pass

        browser = self._browser
        self._browser = None
        try:
            if browser is not None:
                browser.close()
        except Exception:
            pass

        p = self._p
        self._p = None
        try:
            if p is not None:
                p.stop()
        except Exception:
            pass

        proc = self._chrome_proc
        self._chrome_proc = None
        try:
            if not self.keep_browser_open and proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except Exception:
                    proc.kill()
        except Exception:
            pass



class ChinaBooksScanWorker(QObject):
    log = pyqtSignal(str)
    progress = pyqtSignal(int)
    busy = pyqtSignal(bool)
    finished = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, db_path: str | Path, parent=None):
        super().__init__(parent)
        self.db_path = str(db_path)
        self._stop = False

    def stop(self):
        self._stop = True
        print("[CHINA_SCAN] stop requested", flush=True)

    def _log(self, text: str):
        text = str(text or "")
        print(text, flush=True)
        self.log.emit(text)

    def _make_session(self) -> requests.Session:
        sess = requests.Session()
        sess.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/145.0.0.0 Safari/537.36"
                ),
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7,zh-CN;q=0.6",
                "Cache-Control": "no-cache",
                "Pragma": "no-cache",
            }
        )
        return sess
    
    def _build_toc_url(self, *, domain: str, ext_id: str | int) -> str:
        site = get_site_runtime(domain)
        toc_url = site.toc_url(ext_id)
        if toc_url:
            return toc_url
        # Built-in sources own their URL shape.  Silently inventing
        # /book/{id}/index.html turns a profile/configuration error into a fake
        # network/parsing failure and was the source of several false OKs.
        if site.module is not None:
            if site.profile is None:
                raise RuntimeError(f"source_unsupported:{site.domain or domain}")
            raise RuntimeError(
                f"source_config_error:{site.domain or domain}: book/toc URL template is not configured"
            )
        clean_domain = str(domain or "").strip().lower()
        # Compatibility for unknown legacy numeric range scanners only.
        return f"https://{clean_domain}/book/{int(ext_id or 0)}/index.html"

    def _get_site_config(self, domain: str) -> dict:
        fallback = {
            "book_wait_css": [".booknav2", ".booknav2 h1", ".bookbox", ".mybox"],
            "toc_wait_css": [
                "#allchapter li a",
                "#tab_chapters ul li a",
                "ul.gustime li a",
                ".catalog li a",
                ".catalog a",
                "#loadmore",
            ],
            "toc_selectors": [
                "#allchapter li a",
                "#tab_chapters ul li a",
                "ul.gustime li a",
                ".catalog li a",
                ".catalog a",
            ],
            "has_loadmore": True,
        }
        return get_site_runtime(domain).catalog_config(fallback)


    def _normalize_chapter_title_for_dedupe(self, title: str) -> str:
        s = str(title or "").strip().lower()
        if not s:
            return ""
        s = re.sub(r"\s+", "", s)
        s = re.sub(r"[《》「」『』【】\[\]\(\)（）<>〈〉·•,.;:!?\"'“”‘’\-—_~`|/\\]+", "", s)
        return s.strip()


    def _extract_toc_entries_from_html(
        self,
        *,
        raw_html: str,
        base_url: str,
        toc_selectors: list[str],
        max_items: int = 5000,
    ) -> list[dict]:
        site = get_site_runtime(base_url)
        if site.profile is not None:
            book_id = site.profile.extract_book_id(base_url)
            return site.extract_toc_entries(
                raw_html,
                base_url=base_url,
                book_id=book_id,
                selectors=toc_selectors,
                max_items=max_items,
            )
        try:
            doc = lxml_html.fromstring(raw_html or "")
        except Exception:
            return []

        found: list[dict] = []
        seen_urls: set[str] = set()
        last_title_norm = ""

        for css in toc_selectors:
            try:
                nodes = doc.cssselect(css)
            except Exception:
                nodes = []

            for a in nodes:
                href = str(a.get("href") or "").strip()
                title = " ".join([x.strip() for x in a.itertext() if str(x).strip()]).strip()

                if not href or not title:
                    continue

                full_url = urljoin(base_url, href)

                if full_url in seen_urls:
                    continue

                title_norm = self._normalize_chapter_title_for_dedupe(title)

                # Усиленная защита: если подряд в оглавлении идет то же название,
                # считаем это дублем ссылки/зеркалом и не добавляем.
                if title_norm and title_norm == last_title_norm:
                    self._log(
                        f"[CHINA_SCAN] skip duplicate TOC title | "
                        f"title={title!r} | url={full_url}"
                    )
                    seen_urls.add(full_url)
                    continue

                seen_urls.add(full_url)
                last_title_norm = title_norm

                found.append(
                    {
                        "title": title,
                        "url": full_url,
                    }
                )

                if len(found) >= int(max_items or 5000):
                    return found

            if found:
                return found

        return found

    def _fetch_html_external(
        self,
        *,
        ext: ManagerExternalChromeSession,
        page_url: str,
        wait_css: list[str],
        timeout_sec: int,
    ) -> str:
        page = ext.page
        if page is None or page.is_closed():
            raise RuntimeError("External Chrome page is not ready")

        site = get_site_runtime(page_url)
        page.goto(page_url, wait_until="domcontentloaded", timeout=max(10, int(timeout_sec)) * 1000)

        normal_timeout = max(5, int(timeout_sec))
        normal_deadline = time.monotonic() + normal_timeout
        verification_started: float | None = None

        while True:
            if self._stop:
                raise RuntimeError("aborted")

            try:
                html_now = page.content() or ""
            except Exception:
                html_now = ""

            if site.page_looks_missing(html_now, page_url=page_url):
                return html_now

            now = time.monotonic()
            try:
                page_title = str(page.title() or "")
            except Exception:
                page_title = ""
            if site.looks_like_verification(html_now, page_title=page_title, page_url=page_url):
                if verification_started is None:
                    verification_started = now
                    self._log(f"[CHINA_SCAN] verify/anti-bot detected; waiting up to 300s | url={page_url}")
                if now - verification_started >= 300.0:
                    raise RuntimeError(f"verify/anti-bot did not clear within 300s | url={page_url}")
                page.wait_for_timeout(1000)
                continue

            if verification_started is not None:
                self._log(f"[CHINA_SCAN] verify/anti-bot cleared | url={page_url}")
                verification_started = None
                normal_deadline = now + normal_timeout

            if now >= normal_deadline:
                self._log(f"[CHINA_SCAN] wait timeout {timeout_sec}s | url={page_url}")
                return page.content()

            decision = site.browser_readiness(
                page,
                page_url=page_url,
                html_text=html_now,
                wait_css=wait_css,
            )
            if decision.ready:
                if decision.settle_ms > 0:
                    page.wait_for_timeout(decision.settle_ms)
                return page.content()

            page.wait_for_timeout(decision.poll_ms)


    def _small_delay(self, a: float = 0.7, b: float = 1.8) -> None:
        import random

        sec = random.uniform(a, b)
        self._log(f"[CHINA_SCAN] ⏳ Random delay {sec:.2f}s")
        time.sleep(sec)

    def _expand_toc_if_needed(self, *, ext: ManagerExternalChromeSession) -> None:
        page = ext.page
        if page is None or page.is_closed():
            return

        site = get_site_runtime(str(getattr(page, "url", "") or ""))
        if site.profile is not None and site.has_browser_toc_expansion:
            book_id = site.profile.extract_book_id(str(getattr(page, "url", "") or ""))
            if book_id:
                site.expand_toc(
                    page,
                    book_id=book_id,
                    expected_count=0,
                    timeout_sec=20,
                    stop_cb=lambda: bool(self._stop),
                    click_fn=self._click_locator_best_effort,
                    log_fn=self._log,
                )
                return

        chapter_items_css = "#allchapter li, #tab_chapters ul li, ul.gustime li, .catalog li"
        loadmore_css = "a#loadmore, #loadmore, a.more-btn"

        for attempt in range(1, 6):
            if self._stop:
                return

            try:
                btn = page.locator(loadmore_css).first
                if btn.count() <= 0:
                    return
                if not btn.is_visible():
                    return
            except Exception:
                return

            try:
                before = page.locator(chapter_items_css).count()
            except Exception:
                before = 0

            try:
                txt = (btn.text_content(timeout=1000) or "").strip()
            except Exception:
                txt = ""

            self._log(f"[CHINA_SCAN] loadmore attempt {attempt} | before={before} | text={txt!r}")

            self._click_locator_best_effort(page, btn, "loadmore")

            grew = False
            started = time.time()
            while time.time() - started < 8.0:
                if self._stop:
                    return

                page.wait_for_timeout(300)

                try:
                    after = page.locator(chapter_items_css).count()
                except Exception:
                    after = before

                try:
                    still_visible = btn.count() > 0 and btn.is_visible()
                except Exception:
                    still_visible = False

                if after > before:
                    self._log(f"[CHINA_SCAN] loadmore success | {before} -> {after}")
                    grew = True
                    break

                if not still_visible:
                    self._log(f"[CHINA_SCAN] loadmore disappeared")
                    grew = True
                    break

            if not grew:
                self._log("[CHINA_SCAN] loadmore no growth detected; stop clicking")
                return

    def _click_locator_best_effort(self, page, locator, label: str) -> str:
        try:
            self._log(f"[CHINA_SCAN] [CLICK] {label} try: playwright click")
            locator.click(timeout=5000)
            page.wait_for_timeout(400)
            return "playwright_click"
        except Exception as e:
            self._log(f"[CHINA_SCAN] [CLICK] {label} fail: playwright click | {e}")

        try:
            self._log(f"[CHINA_SCAN] [CLICK] {label} try: force click")
            locator.click(timeout=5000, force=True)
            page.wait_for_timeout(400)
            return "force_click"
        except Exception as e:
            self._log(f"[CHINA_SCAN] [CLICK] {label} fail: force click | {e}")

        try:
            self._log(f"[CHINA_SCAN] [CLICK] {label} try: dispatch_event click")
            locator.dispatch_event("click")
            page.wait_for_timeout(400)
            return "dispatch_event_click"
        except Exception as e:
            self._log(f"[CHINA_SCAN] [CLICK] {label} fail: dispatch_event click | {e}")

        try:
            self._log(f"[CHINA_SCAN] [CLICK] {label} try: HTMLElement.click()")
            locator.evaluate("el => el.click()")
            page.wait_for_timeout(400)
            return "element_click"
        except Exception as e:
            self._log(f"[CHINA_SCAN] [CLICK] {label} fail: HTMLElement.click() | {e}")

        try:
            self._log(f"[CHINA_SCAN] [CLICK] {label} try: scrollIntoView + click")
            locator.evaluate(
                """
                el => {
                    el.scrollIntoView({block: 'center', inline: 'center'});
                    el.click();
                }
                """
            )
            page.wait_for_timeout(500)
            return "scroll_click"
        except Exception as e:
            self._log(f"[CHINA_SCAN] [CLICK] {label} fail: scrollIntoView + click | {e}")

        raise RuntimeError(f"Не удалось прожать {label}")


    @pyqtSlot(object)
    def run(self, payload: object):
        self._stop = False
        self.busy.emit(True)

        local_db: ChineseProjectsDatabase | None = None
        ext: ManagerExternalChromeSession | None = None

        found_count = 0
        error_count = 0
        session_id = 0

        try:
            task = payload if isinstance(payload, dict) else {}

            domain = str(task.get("domain") or "").strip().lower()
            url_template = str(task.get("url_template") or "").strip()
            id_from = int(task.get("id_from") or 0)
            id_to = int(task.get("id_to") or 0)
            timeout_sec = int(task.get("timeout_sec") or 20)

            fetch_mode = str(task.get("fetch_mode") or "").strip().lower()
            chrome_exe = str(task.get("chrome_exe") or "").strip()
            profile_dir = str(task.get("profile_dir") or "").strip()
            reverse_order = bool(task.get("reverse_order"))

            if not domain:
                raise ValueError("Пустой domain.")
            if not url_template or "{id}" not in url_template:
                raise ValueError("Шаблон URL должен содержать {id}.")
            if id_from <= 0 or id_to <= 0:
                raise ValueError("Некорректный диапазон ID.")

            if not fetch_mode:
                fetch_mode = "external_chrome"

            if fetch_mode not in {"auto", "external_chrome"}:
                fetch_mode = "auto"

            if not profile_dir:
                profile_dir = str(Path.cwd() / "data" / "china_scan_profile")

            if fetch_mode == "external_chrome" and not chrome_exe:
                raise RuntimeError("Для режима external_chrome нужен путь к chrome.exe")

            Path(profile_dir).mkdir(parents=True, exist_ok=True)

            site_cfg = self._get_site_config(domain)

            local_db = ChineseProjectsDatabase(self.db_path)

            session_id = local_db.start_scan_session(
                domain=domain,
                range_from_id=id_from,
                range_to_id=id_to,
            )

            self._log(
                f"[CHINA_SCAN] start | domain={domain} | range={id_from}-{id_to} | "
                f"reverse={reverse_order} | fetch_mode={fetch_mode} | profile_dir={profile_dir}"
            )

            total = max(1, abs(id_to - id_from) + 1)

            if fetch_mode == "external_chrome":
                ext = ManagerExternalChromeSession(
                    chrome_exe=chrome_exe,
                    user_data_dir=profile_dir,
                    start_url=url_template.format(id=id_from),
                    keep_browser_open=False,
                )
                ext.start(ui_log_fn=self._log)
                self._log("[CHINA_SCAN] external chrome ready (single session for all books)")

            with self._make_session() as sess:
                scan_range = (
                    range(id_to, id_from - 1, -1)
                    if reverse_order
                    else range(id_from, id_to + 1)
                )

                for index, ext_id in enumerate(scan_range, start=1):
                    if self._stop:
                        self._log("[CHINA_SCAN] stopped by user")
                        break

                    book_url = url_template.format(id=ext_id)
                    toc_url = self._build_toc_url(domain=domain, ext_id=ext_id)

                    try:
                        parsed = None
                        chapter_count = 0
                        toc_entries: list[dict] = []

                        if fetch_mode == "external_chrome":
                            self._log(f"[CHINA_SCAN] open: {book_url}")
                            book_html = self._fetch_html_external(
                                ext=ext,
                                page_url=book_url,
                                wait_css=site_cfg["book_wait_css"],
                                timeout_sec=timeout_sec,
                            )
                            self._small_delay(0.6, 1.4)

                            parsed = parse_book_page(
                                url=book_url,
                                html_text=book_html,
                                final_url=book_url,
                            )

                            if not parsed.exists or not str(parsed.cn_title or "").strip():
                                self._log(f"[CHINA_SCAN] skip id={ext_id} | no valid title")
                                pct = int(index * 100 / total)
                                self.progress.emit(max(0, min(100, pct)))
                                continue

                            self._log(f"[CHINA_SCAN] toc: {toc_url}")
                            if toc_url == book_url:
                                toc_html = book_html
                            else:
                                toc_html = self._fetch_html_external(
                                    ext=ext,
                                    page_url=toc_url,
                                    wait_css=site_cfg["toc_wait_css"],
                                    timeout_sec=timeout_sec,
                                )
                                self._small_delay(0.3, 0.8)

                            if site_cfg.get("has_loadmore"):
                                self._expand_toc_if_needed(ext=ext)
                                page = ext.page
                                toc_html = page.content() if page is not None and not page.is_closed() else toc_html

                            site = get_site_runtime(domain)
                            if site.has_browser_toc_collector:
                                page = ext.page
                                if page is None or page.is_closed():
                                    raise RuntimeError("External Chrome page is not ready for browser TOC collection")
                                toc_collection = site.collect_toc_entries_browser(
                                    page,
                                    toc_html,
                                    first_url=toc_url,
                                    book_id=ext_id,
                                    selectors=site_cfg["toc_selectors"],
                                    max_items=5000,
                                    timeout_sec=timeout_sec,
                                    stop_cb=lambda: bool(self._stop),
                                    log_fn=self._log,
                                )
                                if toc_collection is None:
                                    raise RuntimeError("browser TOC collector returned no result")
                            else:
                                toc_collection = site.collect_toc_entries(
                                    toc_html,
                                    first_url=toc_url,
                                    book_id=ext_id,
                                    fetch_html=lambda page_url: self._fetch_html_external(
                                        ext=ext,
                                        page_url=page_url,
                                        wait_css=site_cfg["toc_wait_css"],
                                        timeout_sec=timeout_sec,
                                    ),
                                    selectors=site_cfg["toc_selectors"],
                                    max_items=5000,
                                    log_fn=self._log,
                                )
                            toc_entries = list(toc_collection.entries)
                            chapter_count = len(toc_entries)

                            self._log(
                                f"[CHINA_SCAN] toc parsed | ext_id={ext_id} | entries={chapter_count}"
                            )

                        else:
                            self._log(f"[CHINA_SCAN] open: {book_url}")
                            resp = sess.get(book_url, timeout=timeout_sec)
                            final_book_url = str(resp.url or book_url)
                            book_html = resp.text or ""

                            parsed = parse_book_page(
                                url=book_url,
                                html_text=book_html,
                                final_url=final_book_url,
                            )

                            if not parsed.exists or not str(parsed.cn_title or "").strip():
                                self._log(f"[CHINA_SCAN] skip id={ext_id} | no valid title")
                                pct = int(index * 100 / total)
                                self.progress.emit(max(0, min(100, pct)))
                                continue

                            self._log(f"[CHINA_SCAN] toc: {toc_url}")
                            toc_resp = sess.get(toc_url, timeout=timeout_sec)
                            toc_html = toc_resp.text or ""

                            site = get_site_runtime(domain)
                            toc_collection = site.collect_toc_entries(
                                toc_html,
                                first_url=toc_url,
                                book_id=ext_id,
                                fetch_html=lambda page_url: str(sess.get(page_url, timeout=timeout_sec).text or ""),
                                selectors=site_cfg["toc_selectors"],
                                max_items=5000,
                                log_fn=self._log,
                            )
                            toc_entries = list(toc_collection.entries)
                            chapter_count = len(toc_entries)

                        if chapter_count <= 0:
                            raise RuntimeError("empty_toc")

                        normalized = normalize_cn_title(parsed.cn_title)
                        source_domain = parsed.domain or extract_domain(book_url) or domain
                        source_book_url = parsed.book_url or book_url
                        source_external_id = parsed.external_book_id or extract_external_book_id(book_url) or str(ext_id)

                        book_id, created = local_db.upsert_book_with_source(
                            cn_title=parsed.cn_title,
                            title_normalized=normalized,
                            domain=source_domain,
                            book_url=source_book_url,
                            external_book_id=source_external_id,
                            chapter_count=chapter_count,
                            last_scan_status="toc_pending",
                            last_error="",
                            rulate_status="unknown",
                        )

                        saved_count = local_db.replace_book_toc_entries(
                            book_id=book_id,
                            source_url=toc_url,
                            entries=toc_entries,
                        )
                        persisted_count = len(local_db.get_book_toc_entries(book_id))
                        if saved_count <= 0 or persisted_count <= 0:
                            local_db.set_book_chapter_count(book_id, max(0, persisted_count))
                            local_db.add_or_update_source(
                                book_id=book_id,
                                domain=source_domain,
                                book_url=source_book_url,
                                external_book_id=source_external_id,
                                chapter_count=0,
                                is_primary=True,
                                last_scan_status="empty_toc",
                                last_error="TOC was empty after persistence",
                            )
                            raise RuntimeError("empty_toc")
                        if saved_count != chapter_count or persisted_count != chapter_count:
                            local_db.set_book_chapter_count(book_id, max(0, persisted_count))
                            local_db.add_or_update_source(
                                book_id=book_id,
                                domain=source_domain,
                                book_url=source_book_url,
                                external_book_id=source_external_id,
                                chapter_count=persisted_count,
                                is_primary=True,
                                last_scan_status="toc_persist_error",
                                last_error=(
                                    f"TOC persistence mismatch: parsed={chapter_count}, "
                                    f"saved={saved_count}, persisted={persisted_count}"
                                ),
                            )
                            raise RuntimeError(
                                f"toc_persist_mismatch:{chapter_count}/{saved_count}/{persisted_count}"
                            )

                        chapter_count = persisted_count
                        local_db.set_book_chapter_count(book_id, chapter_count)
                        local_db.add_or_update_source(
                            book_id=book_id,
                            domain=source_domain,
                            book_url=source_book_url,
                            external_book_id=source_external_id,
                            chapter_count=chapter_count,
                            is_primary=True,
                            last_scan_status="ok",
                            last_error="",
                        )
                        self._log(
                            f"[CHINA_SCAN] toc saved+verified | book_id={book_id} | "
                            f"ext_id={ext_id} | entries={chapter_count}"
                        )

                        local_db.replace_book_tags(
                            book_id=book_id,
                            tags=list(getattr(parsed, "tags", []) or []),
                            normalize_fn=normalize_tag_text,
                        )

                        found_count += 1
                        self._log(
                            f"[CHINA_SCAN] {'NEW' if created else 'UPD'} "
                            f"book_id={book_id} | ext_id={ext_id} | chapters={chapter_count} | "
                            f"title={parsed.cn_title}"
                        )

                    except Exception as e:
                        error_count += 1
                        self._log(f"[CHINA_SCAN] error id={ext_id} | {e}")

                    pct = int(index * 100 / total)
                    self.progress.emit(max(0, min(100, pct)))

            note = "stopped" if self._stop else ("ok" if error_count == 0 else "errors")
            if session_id > 0 and local_db is not None:
                local_db.finish_scan_session(
                    session_id=session_id,
                    found_count=found_count,
                    error_count=error_count,
                    note=note,
                )

            self.finished.emit(
                {
                    "ok": bool(not self._stop and error_count == 0),
                    "stopped": self._stop,
                    "found_count": found_count,
                    "error_count": error_count,
                }
            )

        except Exception:
            err = traceback.format_exc()
            print(err, flush=True)

            if session_id > 0 and local_db is not None:
                try:
                    local_db.finish_scan_session(
                        session_id=session_id,
                        found_count=found_count,
                        error_count=error_count + 1,
                        note="failed",
                    )
                except Exception as e:
                    print(f"[CHINA_SCAN] finish session error: {e}", flush=True)

            self.failed.emit(err)

        finally:
            try:
                if ext is not None:
                    ext.close()
            except Exception as e:
                print(f"[CHINA_SCAN] ext close error: {e}", flush=True)

            try:
                if local_db is not None:
                    local_db.close()
            except Exception as e:
                print(f"[CHINA_SCAN] db close error: {e}", flush=True)

            self.busy.emit(False)
            
            
            
class ChinaBookTextParseWorker(QObject):
    log = pyqtSignal(str)
    progress = pyqtSignal(int)
    busy = pyqtSignal(bool)
    finished = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(
        self,
        db_path: str | Path,
        *,
        book_id: int,
        profile_dir: str,
        fetch_mode: str = "external_chrome",
        chrome_exe: str = "",
        sel: SiteSelectors | None = None,
        start_chapter_index: int = 1,
        end_chapter_index: int | None = None,
        toc_entries: list[dict] | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.db_path = str(db_path)
        self.book_id = int(book_id or 0)
        self.toc_entries = [dict(entry) for entry in toc_entries] if toc_entries is not None else None
        self.profile_dir = str(profile_dir or "").strip()
        self.fetch_mode = str(fetch_mode or "external_chrome").strip().lower() or "external_chrome"
        self.chrome_exe = str(chrome_exe or "").strip()
        self.sel = sel or SiteSelectors(
            title_css=[".__never_match_title__"],
            content_css=[],
            next_css=[],
            remove_css=[],
            min_text_len=200,
            max_pages=20,
        )
        self.start_chapter_index = max(1, int(start_chapter_index or 1))
        self.end_chapter_index = None if end_chapter_index is None else max(1, int(end_chapter_index))
        self._stop = False

    def stop(self):
        self._stop = True
        print("[CHINA_TEXT] stop requested", flush=True)

    def _log(self, text: str):
        text = str(text or "")
        print(text, flush=True)
        self.log.emit(text)

    @pyqtSlot()
    def run(self):
        db: ChineseProjectsDatabase | None = None
        ext: ManagerExternalChromeSession | None = None

        try:
            self._log(
                f"[CHINA_PARSE] start book_id={self.book_id} | "
                f"range={self.start_chapter_index}-{self.end_chapter_index}"
            )

            if not self.book_id:
                raise RuntimeError("book_id is empty")

            if not self.profile_dir:
                raise RuntimeError("profile_dir is empty")

            db = ChineseProjectsDatabase(self.db_path)

            all_entries = db.get_book_toc_entries(self.book_id)
            if not all_entries:
                raise RuntimeError("TOC пуст")

            entries: list[dict] = []
            for entry in all_entries:
                chapter_index = int(entry.get("chapter_index") or 0)

                if chapter_index < self.start_chapter_index:
                    continue

                if self.end_chapter_index is not None and chapter_index > self.end_chapter_index:
                    continue

                entries.append(entry)

            if not entries:
                raise RuntimeError(
                    f"Не найдены главы в диапазоне "
                    f"{self.start_chapter_index}-{self.end_chapter_index}"
                )

            self._log(
                f"[CHINA_PARSE] TOC sliced | total={len(all_entries)} | "
                f"selected={len(entries)} | "
                f"range={self.start_chapter_index}-{self.end_chapter_index}"
            )

            first_url = str(entries[0].get("chapter_url") or "about:blank")

            ext = ManagerExternalChromeSession(
                chrome_exe=self.chrome_exe,
                user_data_dir=self.profile_dir,
                start_url=first_url,
                keep_browser_open=False,
            )

            ext.start(ui_log_fn=self._log)

            runtime = get_site_runtime(first_url)
            parser_fn = (
                parse_china_text_china_manager_exact
                if runtime.china_manager_exact_text_flow
                else parse_china_text_continuous
            )
            if runtime.china_manager_exact_text_flow:
                self._log(
                    f"[CHINA_PARSE][CHINA_MANAGER_EXACT] enabled | domain={runtime.domain or '-'} | "
                    f"selected={len(entries)} | browser_only=True"
                )

            result = parser_fn(
                entries=entries,
                selectors=self.sel,
                external_session=ext,
                stop_flag=lambda: self._stop,
                log_fn=self._log,
                progress_fn=lambda value: self.progress.emit(int(value)),
            )

            self.finished.emit(result)

        except Exception:
            self.failed.emit(traceback.format_exc())

        finally:
            try:
                if ext is not None:
                    ext.close()
            except Exception as e:
                self._log(f"[CHINA_PARSE] ext close error: {e}")

            try:
                if db is not None:
                    db.close()
            except Exception:
                pass