from __future__ import annotations

import ctypes
import datetime as _dt
import json
import os
import re
import shutil
import threading
import tempfile
from dataclasses import dataclass
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from contextlib import contextmanager

PROFILE_BUSY_USER_MESSAGE = "Профиль занят другим процессом. Закрой Парсер/Загрузчик/Chrome и повтори."
PROFILE_MARKER = ".my_project_profile.json"
STRICT_REQUESTS_COOKIES_MODE = False


class ProfileInUseError(RuntimeError):
    """Raised when profile is currently in use by another process."""




def _resolve_profiles_root_from_env() -> Path | None:
    raw = os.environ.get("MY_PROJECT_PROFILES_ROOT", "").strip()
    if not raw:
        return None
    return Path(raw).expanduser().resolve()


def get_profile_lock_ttl_hours(default: int = 24) -> int:
    raw = os.environ.get("MY_PROJECT_PROFILE_LOCK_TTL_HOURS", "").strip()
    if not raw:
        return default
    try:
        ttl = int(raw)
    except ValueError:
        return default
    return max(1, min(ttl, 24 * 30))


def atomic_write_json(path: Path, payload: Any) -> None:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=target.name + ".", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, target)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)

def get_profiles_root() -> Path:
    root = _resolve_profiles_root_from_env() or (Path.home() / ".my_project" / "profiles")
    root.mkdir(parents=True, exist_ok=True)
    return root


def safe_login_fragment(login: str) -> str:
    raw = (login or "").strip() or "user"
    return re.sub(r"[^a-zA-Z0-9_.-]+", "_", raw)


def get_shared_profile_dir(account_id: int, login: str | None = None) -> Path:
    aid = int(account_id)
    if aid <= 0:
        raise ValueError(f"account_id must be > 0, got {account_id!r}")

    suffix = ""
    if login:
        safe = safe_login_fragment(login)
        if safe:
            suffix = f"_{safe}"

    d = get_profiles_root() / f"acc_{aid}{suffix}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def get_profile_lock_path(profile_dir: Path) -> Path:
    return Path(profile_dir) / ".lock"


def get_requests_cookies_path(account_id: int) -> Path:
    aid = int(account_id)
    if aid <= 0:
        raise ValueError(f"account_id must be > 0, got {account_id!r}")
    cdir = get_profiles_root() / "cookies"
    cdir.mkdir(parents=True, exist_ok=True)
    return cdir / f"cookies_acc_{aid}.json"


def get_profile_busy_user_message() -> str:
    return PROFILE_BUSY_USER_MESSAGE


def get_profile_marker_path(profile_dir: Path) -> Path:
    return Path(profile_dir) / PROFILE_MARKER


def is_profile_initialized(profile_dir: Path) -> bool:
    marker_path = get_profile_marker_path(profile_dir)
    if not marker_path.exists():
        return False
    try:
        data = json.loads(marker_path.read_text(encoding="utf-8"))
    except Exception:
        return False
    return isinstance(data, dict) and int(data.get("schema") or 0) == 1


def write_profile_marker(profile_dir: Path, account_id: int) -> None:
    aid = int(account_id)
    if aid <= 0:
        raise ValueError(f"account_id must be > 0, got {account_id!r}")
    payload = {
        "schema": 1,
        "account_id": aid,
        "created_at": _dt.datetime.utcnow().isoformat(timespec="seconds") + "Z",
    }
    atomic_write_json(get_profile_marker_path(Path(profile_dir)), payload)


def reset_profile_dir(profile_dir: Path) -> None:
    p = Path(profile_dir)
    shutil.rmtree(p, ignore_errors=True)
    p.mkdir(parents=True, exist_ok=True)


def ensure_fresh_profile(profile_dir: Path, account_id: int) -> None:
    p = Path(profile_dir)
    p.mkdir(parents=True, exist_ok=True)
    marker_path = get_profile_marker_path(p)

    must_reset = False
    data: dict[str, Any] = {}
    if not marker_path.exists():
        must_reset = True
    else:
        try:
            raw = json.loads(marker_path.read_text(encoding="utf-8"))
            data = raw if isinstance(raw, dict) else {}
        except Exception:
            must_reset = True

    if not must_reset:
        try:
            schema = int(data.get("schema") or 0)
        except Exception:
            schema = 0
        try:
            marker_account_id = int(data.get("account_id") or 0)
        except Exception:
            marker_account_id = 0
        if schema != 1 or marker_account_id != int(account_id):
            must_reset = True

    if must_reset:
        reset_profile_dir(p)
        write_profile_marker(p, account_id)


def _parse_created_at(value: Any) -> _dt.datetime | None:
    if not value or not isinstance(value, str):
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = _dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=_dt.timezone.utc)
    return dt.astimezone(_dt.timezone.utc)


def _is_pid_alive_posix(pid: int) -> bool | None:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except Exception:
        return None


def _is_pid_alive_windows(pid: int) -> bool | None:
    kernel32 = ctypes.windll.kernel32
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    STILL_ACTIVE = 259

    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        err = ctypes.GetLastError()
        if err == 5:  # Access denied -> process exists
            return True
        return False

    try:
        code = ctypes.c_ulong()
        ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        if not ok:
            return None
        return int(code.value) == STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def _is_pid_alive(pid: int) -> bool | None:
    if pid <= 0:
        return False
    if os.name == "nt":
        alive = _is_pid_alive_windows(pid)
        if alive is not None:
            return alive
        return _is_pid_alive_posix(pid)
    return _is_pid_alive_posix(pid)


class ProfileLock:
    STALE_TTL_HOURS = 24

    def __init__(self, profile_dir: Path, stale_ttl_hours: int | None = None):
        self.profile_dir = Path(profile_dir)
        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self.lock_path = get_profile_lock_path(self.profile_dir)
        self._owned = False
        self._owner_pid = os.getpid()
        self._stale_ttl_hours = int(stale_ttl_hours or get_profile_lock_ttl_hours(self.STALE_TTL_HOURS))

    def _owner_payload(self) -> dict[str, Any]:
        return {
            "pid": self._owner_pid,
            "created_at": _dt.datetime.utcnow().isoformat(timespec="seconds") + "Z",
            "profile_dir": str(self.profile_dir),
        }

    def _try_acquire_once(self) -> bool:
        payload = self._owner_payload()
        try:
            with self.lock_path.open("x", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False)
                f.write("\n")
            self._owned = True
            return True
        except FileExistsError:
            return False

    def _read_existing_payload(self) -> dict[str, Any]:
        try:
            text = self.lock_path.read_text(encoding="utf-8").strip()
            data = json.loads(text) if text else {}
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _is_stale_payload(self, payload: dict[str, Any]) -> tuple[bool, str]:
        pid_raw = payload.get("pid")
        try:
            pid = int(pid_raw)
        except Exception:
            pid = -1

        if pid <= 0:
            return True, "pid_missing_or_invalid"

        alive = _is_pid_alive(pid)
        if alive is False:
            return True, f"pid_dead:{pid}"

        created_at = _parse_created_at(payload.get("created_at"))
        if created_at is None:
            return True, "created_at_missing_or_invalid"

        age = _dt.datetime.now(_dt.timezone.utc) - created_at
        if age.total_seconds() > self._stale_ttl_hours * 3600:
            return True, f"ttl_expired:{int(age.total_seconds())}s"

        if alive is None:
            return False, "pid_status_unknown_but_ttl_fresh"
        return False, "owner_alive"

    def _raise_busy(self, payload: dict[str, Any]) -> None:
        raise ProfileInUseError(get_profile_busy_user_message())

    def acquire(self) -> None:
        if self._try_acquire_once():
            return

        payload = self._read_existing_payload()
        stale, reason = self._is_stale_payload(payload)
        if stale:
            try:
                self.lock_path.unlink(missing_ok=True)
            except Exception as e:
                raise ProfileInUseError(
                    f"{get_profile_busy_user_message()} "
                    f"lock={self.lock_path} stale_reason={reason} unlink_error={e} owner={payload}"
                )
            if self._try_acquire_once():
                return

        raise ProfileInUseError(
            f"{get_profile_busy_user_message()} "
            f"lock={self.lock_path} stale={stale} reason={reason} owner={payload}"
        )

    def release(self) -> None:
        if not self._owned:
            return

        current_owner_pid = None
        if self.lock_path.exists():
            try:
                data = json.loads(self.lock_path.read_text(encoding="utf-8"))
                current_owner_pid = int(data.get("pid")) if isinstance(data, dict) else None
            except Exception:
                current_owner_pid = None

        if current_owner_pid is not None and current_owner_pid != self._owner_pid:
            raise RuntimeError(
                "Refusing to release lock owned by another process: "
                f"lock={self.lock_path} expected_pid={self._owner_pid} actual_pid={current_owner_pid}"
            )

        try:
            self.lock_path.unlink(missing_ok=True)
        finally:
            self._owned = False

    def __enter__(self) -> "ProfileLock":
        self.acquire()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.release()


@dataclass
class ProfileLease:
    account_id: int
    lock: ProfileLock
    inproc_acquired: bool


def acquire_profile(profile_dir: Path, account_id: int) -> ProfileLease:
    aid = int(account_id)
    if aid <= 0:
        raise ValueError(f"account_id must be > 0, got {account_id!r}")

    inproc_acquired = InProcessProfileRegistry.try_acquire(aid)
    if not inproc_acquired:
        raise ProfileInUseError(get_profile_busy_user_message())

    lock = ProfileLock(Path(profile_dir))
    try:
        lock.acquire()
    except Exception:
        InProcessProfileRegistry.release(aid)
        raise

    return ProfileLease(account_id=aid, lock=lock, inproc_acquired=True)


def release_profile(lease: ProfileLease | None) -> None:
    if lease is None:
        return
    try:
        lease.lock.release()
    finally:
        if lease.inproc_acquired:
            InProcessProfileRegistry.release(int(lease.account_id))


class InProcessProfileRegistry:
    _lock = threading.Lock()
    _busy_accounts: set[int] = set()

    @classmethod
    def try_acquire(cls, account_id: int) -> bool:
        aid = int(account_id)
        if aid <= 0:
            raise ValueError(f"account_id must be > 0, got {account_id!r}")
        with cls._lock:
            if aid in cls._busy_accounts:
                return False
            cls._busy_accounts.add(aid)
            return True

    @classmethod
    def release(cls, account_id: int) -> None:
        aid = int(account_id)
        with cls._lock:
            cls._busy_accounts.discard(aid)


@contextmanager
def inprocess_account_guard(account_id: int):
    acquired = InProcessProfileRegistry.try_acquire(account_id)
    try:
        yield acquired
    finally:
        if acquired:
            InProcessProfileRegistry.release(account_id)


@contextmanager
def managed_browser_profile(profile_dir, account_id: int, headless: bool = False, extra_args: list = None):
    """
    Универсальный менеджер контекста: захватывает профиль, запускает Chrome
    и гарантированно всё закрывает/освобождает при выходе или ошибке.
    """
    if extra_args is None:
        extra_args = [
            "--disable-blink-features=AutomationControlled",
            "--disable-gpu",
            "--disable-software-rasterizer",
        ]

    # Playwright импортируем локально, чтобы не сломать логику, если он не установлен
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise RuntimeError("Playwright не установлен")

    lease = None
    ctx = None
    try:
        # Эти функции уже есть в вашем l2_profiles.py
        lease = acquire_profile(profile_dir, account_id)
        ensure_fresh_profile(profile_dir, account_id)
        
        with sync_playwright() as p:
            launch_kwargs = dict(
                user_data_dir=str(profile_dir),
                headless=headless,
                args=extra_args + [
                    "--disable-gpu",
                    "--disable-software-rasterizer",
                ],
                viewport={"width": 1200, "height": 850},
            )

            if not headless:
                launch_kwargs["channel"] = "chrome"

            ctx = p.chromium.launch_persistent_context(**launch_kwargs)
            write_profile_marker(profile_dir, account_id)
            
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            yield ctx, page
            
    finally:
        if ctx is not None:
            try: ctx.close()
            except Exception: pass
        if lease is not None:
            try: release_profile(lease)
            except Exception: pass