import datetime
import hashlib
import os
import re
import unicodedata
import uuid
from collections import deque
from pathlib import Path
from typing import Any, Callable, Optional


_LIVE_BLOG_RING = deque(maxlen=5000)
_LOG_SINK: Callable[[str], None] | None = None


def ensure_dir(path: str):
    os.makedirs(path, exist_ok=True)


def set_log_sink(sink: Callable[[str], None] | None) -> None:
    global _LOG_SINK
    _LOG_SINK = sink if callable(sink) else None


def _safe_sink_emit(line: str) -> None:
    try:
        if _LOG_SINK is not None:
            _LOG_SINK(line)
            return
        print(line)
    except Exception:
        try:
            print(line)
        except Exception:
            # optional diagnostics: logging must never crash caller
            pass


def log_msg(
    message: str,
    *legacy_args: Any,
    level: str = "INFO",
    ctx: dict | None = None,
    exc: Exception | None = None,
) -> None:
    """
    Unified logging facade.

    Backward compatibility:
    - log_msg("message")
    - log_msg(ui_log_fn, "LEVEL", "message")
    """
    try:
        # backward-compatible bridge for legacy style: log_msg(ui_log_fn, "LEVEL", "message")
        if callable(message):
            ui_log_fn = message
            lvl = str(legacy_args[0]) if len(legacy_args) >= 1 else str(level)
            msg = str(legacy_args[1]) if len(legacy_args) >= 2 else ("" if ctx is None else str(ctx))
            ts = datetime.datetime.now().strftime("%H:%M:%S")
            try:
                ui_log_fn(f"[{ts}] {lvl} {msg}")
            except Exception as e:
                _safe_sink_emit(f"[{ts}] [WARN] ui_log_fn emit failed | exc={e!r}")
            return

        ts = datetime.datetime.now().strftime("%H:%M:%S")
        lvl = str(level or "INFO").upper()
        msg = str(message)

        details: list[str] = []
        if ctx:
            try:
                details.append("ctx=" + ", ".join(f"{k}={v!r}" for k, v in sorted(ctx.items())))
            except Exception:
                details.append(f"ctx={ctx!r}")
        if exc is not None:
            details.append(f"exc={exc!r}")

        line = f"[{ts}] [{lvl}] {msg}"
        if details:
            line += " | " + " | ".join(details)

        _LIVE_BLOG_RING.append(line)
        _safe_sink_emit(line)
    except Exception:
        # optional diagnostics: logging must never crash caller
        pass


def blog(msg: str) -> None:
    log_msg(msg)


def blog_tail(n: int = 200) -> list[str]:
    if n <= 0:
        return []
    return list(_LIVE_BLOG_RING)[-n:]

def make_req_id(prefix: str = "REQ") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def detect_chrome_exe() -> Optional[str]:
    candidates = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    ]
    for p in candidates:
        if os.path.isfile(p):
            return p
    return None


def normalize_text(s: str) -> str:
    s = (s or "").replace("\u00a0", " ")
    s = re.sub(r"[ \t\r\f\v]+", " ", s)
    s = s.replace("\r\n", "\n").replace("\r", "\n")
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()


def _log_safe(log_fn, msg: str) -> None:
    try:
        if callable(log_fn):
            log_fn(str(msg))
    except Exception:
        pass


def _ensure_dir(p: str):
    os.makedirs(p, exist_ok=True)


def _safe_stem(path: str) -> str:
    name = Path(path).stem
    name = re.sub(r"[^\w\-. ]+", "_", name, flags=re.UNICODE).strip()
    return name or "file"


def _fingerprint(path: str) -> str:
    try:
        st = os.stat(path)
        key = f"{path}|{st.st_mtime_ns}|{st.st_size}".encode("utf-8", "ignore")
    except Exception:
        key = path.encode("utf-8", "ignore")
    return hashlib.sha1(key).hexdigest()[:10]


def strip_line_leading_whitespace(text: str) -> str:
    if not text:
        return ""

    lead_trash_re = re.compile(
        r"^[\s\u00a0\u2000-\u200f\u202f\u205f\u3000\ufeff]+",
        flags=re.UNICODE,
    )

    bad_substrings = [
        "101kks.com",
        "請記住", "记住", "網站", "网站",
        "章節更新", "章节更新",
        "觀看最快", "观看最快",
        "最快的章節", "最快的章节",
    ]

    cleaned_lines = []
    prev_was_empty = False

    for ln in text.splitlines():
        ln = lead_trash_re.sub("", ln)
        ln = ln.replace("\u200b", "").replace("\ufeff", "")

        norm = unicodedata.normalize("NFKC", ln).lower()
        if any(bad in norm for bad in bad_substrings):
            continue

        ln = ln.strip()
        if not ln:
            if prev_was_empty:
                continue
            cleaned_lines.append("")
            prev_was_empty = True
        else:
            cleaned_lines.append(ln)
            prev_was_empty = False

    return "\n".join(cleaned_lines).strip()


def hostname_from_url(url: str) -> str:
    u = re.sub(r"^https?://", "", url.strip(), flags=re.I)
    host = u.split("/", 1)[0]
    host = re.sub(r"^www\.", "", host, flags=re.I)
    return host.lower()
