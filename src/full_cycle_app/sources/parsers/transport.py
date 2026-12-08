# -*- coding: utf-8 -*-
from __future__ import annotations

from typing import Tuple
from full_cycle_app.common.utils import log_msg
import requests
import time
import traceback

def make_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.7,en;q=0.6",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
        "Upgrade-Insecure-Requests": "1",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "none",
        "Sec-Fetch-User": "?1",
    })
    return s

def fetch_html(session: requests.Session, url: str, timeout: int = 25, retries: int = 3, ui_log_fn=None) -> Tuple[str, int]:
    """
    Возвращает (html_text, status_code).
    При 403 сохраняет дамп и выбрасывает HTTPError (чтобы parse_chapter мог включить fallback).
    """
    ui_log_fn = ui_log_fn or (lambda x: None)
    last_err = None

    for attempt in range(1, retries + 1):
        t0 = time.time()
        try:
            req_headers = dict(session.headers)
            if "Referer" in req_headers:
                del req_headers["Referer"]

            log_msg(ui_log_fn, "➡️", f"HTTP GET (attempt {attempt}/{retries}) {url}")
            log_msg(ui_log_fn, "🔎", f"Req: UA={req_headers.get('User-Agent','')[:70]}... Lang={req_headers.get('Accept-Language')}")

            r = session.get(url, timeout=timeout, allow_redirects=True, headers=req_headers)
            dt = time.time() - t0

            log_msg(ui_log_fn, "⬅️", f"HTTP {r.status_code} in {dt:.2f}s | final_url={r.url}")

            if r.history:
                chain = " -> ".join([f"{h.status_code}:{h.url}" for h in r.history] + [f"{r.status_code}:{r.url}"])
                log_msg(ui_log_fn, "↪️", f"Redirect chain: {chain}")

            server = r.headers.get("Server", "")
            cf_ray = r.headers.get("CF-RAY", "")
            location = r.headers.get("Location", "")
            set_cookie = "yes" if ("set-cookie" in {k.lower() for k in r.headers.keys()}) else "no"
            log_msg(ui_log_fn, "🧩", f"Resp: Server={server} CF-RAY={cf_ray} Location={location} Set-Cookie={set_cookie}")

            r.raise_for_status()

            if not r.encoding or r.encoding.lower() == "iso-8859-1":
                r.encoding = r.apparent_encoding or "utf-8"

            return r.text, r.status_code

        except Exception as e:
            last_err = e
            dt = time.time() - t0
            log_msg(ui_log_fn, "⚠️", f"fetch failed attempt {attempt}/{retries} in {dt:.2f}s: {e}")

            meta = {
                "url": url,
                "attempt": attempt,
                "exception": str(e),
                "traceback": traceback.format_exc(),
            }

            time.sleep(1.2 + (attempt - 1) * 1.5)

    raise RuntimeError(f"Не удалось скачать страницу: {url}\n{last_err}")
