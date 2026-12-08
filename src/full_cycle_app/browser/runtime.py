from __future__ import annotations
import json
import os
import re
import subprocess
import logging
import time
from contextlib import contextmanager
from pathlib import Path
def _contains_playwright_chromium(root: Path) -> bool:
    """Return True only for a Playwright cache that actually contains a Chromium executable."""
    if not root.is_dir():
        return False
    executable_names = {"chrome.exe", "chrome", "chrome-headless-shell.exe", "chrome-headless-shell"}
    try:
        browser_dirs = tuple(root.iterdir())
    except OSError:
        return False
    for browser_dir in browser_dirs:
        if not browser_dir.is_dir() or not browser_dir.name.startswith(("chromium-", "chromium_headless_shell-")):
            continue
        try:
            for candidate in browser_dir.rglob("*"):
                if candidate.is_file() and candidate.name in executable_names:
                    return True
        except OSError:
            continue
    return False
def _normalized_fs_path(value: object) -> str:
    try:
        return os.path.normcase(os.path.abspath(os.fspath(value))).rstrip("\\/")
    except Exception:
        return ""
def _profile_chrome_root_pids(profile_dir: object) -> set[int]:
    """Return Chrome root processes that explicitly own this --user-data-dir."""
    target = _normalized_fs_path(profile_dir)
    if not target:
        return set()
    roots: set[int] = set()
    try:
        import psutil
        for proc in psutil.process_iter(["pid", "name", "cmdline"]):
            try:
                name = str(proc.info.get("name") or "").lower()
                if "chrome" not in name:
                    continue
                cmdline = [str(arg or "") for arg in (proc.info.get("cmdline") or [])]
                for arg in cmdline:
                    raw = arg.strip().strip('"')
                    if not raw.lower().startswith("--user-data-dir="):
                        continue
                    configured = raw.split("=", 1)[1].strip().strip('"')
                    if _normalized_fs_path(configured) == target:
                        roots.add(int(proc.info["pid"]))
                        break
            except Exception:
                continue
        return roots
    except Exception:
        pass
    # psutil is optional in the packaged app. Windows PowerShell/CIM gives us the
    # same ownership signal without adding a hard dependency.
    if os.name == "nt":
        try:
            command = (
                "$ErrorActionPreference='SilentlyContinue'; "
                "Get-CimInstance Win32_Process -Filter \"Name='chrome.exe'\" | "
                "ForEach-Object { [Console]::WriteLine(('{0}::{1}' -f $_.ProcessId,$_.CommandLine)) }"
            )
            completed = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="ignore",
                timeout=4,
                check=False,
            )
            for line in str(completed.stdout or "").splitlines():
                if "::" not in line:
                    continue
                pid_raw, cmd = line.split("::", 1)
                match = re.search(r'--user-data-dir=(?:"([^"]+)"|(\S+))', str(cmd or ""), flags=re.IGNORECASE)
                if not match:
                    continue
                configured = (match.group(1) or match.group(2) or "").strip().strip('"')
                if _normalized_fs_path(configured) == target:
                    try:
                        roots.add(int(pid_raw.strip()))
                    except Exception:
                        pass
        except Exception:
            pass
    return roots
def _process_tree_pids(root_pids: set[int]) -> set[int]:
    try:
        import psutil
    except Exception:
        return set(root_pids)
    owned = set(int(pid) for pid in root_pids if int(pid) > 0)
    for pid in tuple(owned):
        try:
            proc = psutil.Process(pid)
            owned.update(int(child.pid) for child in proc.children(recursive=True))
        except Exception:
            continue
    return owned
def terminate_owned_profile_chrome(profile_dir: object, owned_pids: set[int] | None = None) -> None:
    """Kill only Chrome processes owned by one app-managed profile.
    Installed Chrome may keep a background process alive after the user closes the
    last visible window. Playwright then has no page to close, but the profile stays
    locked. We identify the browser root by its exact --user-data-dir and terminate
    that process tree; unrelated Chrome windows are never targeted.
    """
    roots = _profile_chrome_root_pids(profile_dir)
    candidates = _process_tree_pids(roots)
    if owned_pids:
        candidates.update(int(pid) for pid in owned_pids if int(pid) > 0)
    if not candidates:
        return
    if os.name == "nt":
        # Prefer roots so taskkill /T also catches renderer/utility children created
        # after the initial ownership snapshot. Fall back to individual owned PIDs.
        targets = roots or candidates
        for pid in sorted(targets):
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                    check=False,
                )
            except Exception:
                pass
        # A manually closed Chrome root can leave an orphan utility process. Kill
        # only PIDs that were recorded as belonging to this managed browser tree.
        try:
            import psutil
            for pid in sorted(candidates):
                try:
                    proc = psutil.Process(pid)
                    if proc.is_running() and "chrome" in str(proc.name() or "").lower():
                        proc.kill()
                except Exception:
                    pass
        except Exception:
            pass
        return
    try:
        import psutil
        processes = []
        for pid in sorted(candidates, reverse=True):
            try:
                processes.append(psutil.Process(pid))
            except Exception:
                pass
        for proc in processes:
            try:
                proc.terminate()
            except Exception:
                pass
        _, alive = psutil.wait_procs(processes, timeout=2.0)
        for proc in alive:
            try:
                proc.kill()
            except Exception:
                pass
    except Exception:
        pass
def normalize_playwright_browser_path() -> None:
    """Undo the legacy browser override when its portable .local-browsers directory is empty/incomplete."""
    configured = str(os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or "").strip()
    if not configured:
        return
    path = Path(configured)
    if path.name == ".local-browsers" and not _contains_playwright_chromium(path):
        os.environ.pop("PLAYWRIGHT_BROWSERS_PATH", None)
def _mark_chrome_profile_clean(profile_dir: object) -> bool:
    # Снимает stale crash-marker Chrome до запуска app-owned профиля, не трогая остальные настройки.
    preferences = Path(profile_dir) / "Default" / "Preferences"
    if not preferences.is_file():
        return False
    temp = preferences.with_name(preferences.name + ".fullcycle.tmp")
    try:
        payload = json.loads(preferences.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            return False
        profile = payload.get("profile")
        if not isinstance(profile, dict):
            profile = {}
            payload["profile"] = profile
        changed = profile.get("exit_type") != "Normal" or profile.get("exited_cleanly") is not True
        if not changed:
            return False
        profile["exit_type"] = "Normal"
        profile["exited_cleanly"] = True
        temp.write_text(
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )
        os.replace(temp, preferences)
        return True
    except Exception:
        return False
    finally:
        try:
            temp.unlink(missing_ok=True)
        except Exception:
            pass
def _chrome_launch_args(extra_args: list | None) -> list[str]:
    # Добавляет общие быстрые startup-флаги Chrome и не дублирует уже переданные параметры.
    args = list(extra_args) if extra_args is not None else [
        "--disable-blink-features=AutomationControlled",
        "--disable-gpu",
        "--disable-software-rasterizer",
    ]
    for value in (
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-session-crashed-bubble",
        "--disable-search-engine-choice-screen",
    ):
        if value not in args:
            args.append(value)
    return args
def _is_windows() -> bool:
    return os.name == "nt"


def _show_owned_chrome_without_activation(owned_pids: set[int]) -> bool:
    """Show this app's Chrome window behind other windows, without stealing focus.

    Only the exact profile-owned Chrome process tree is eligible. No generic
    window-title matching, foreground-switch calls or system-wide focus hacks.
    """
    if not _is_windows() or not owned_pids:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        user32.EnumWindows.argtypes = (callback_type, wintypes.LPARAM)
        user32.EnumWindows.restype = wintypes.BOOL
        user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
        user32.GetClassNameW.restype = ctypes.c_int
        user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
        user32.SetWindowPos.argtypes = (
            wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, wintypes.UINT,
        )
        user32.SetWindowPos.restype = wintypes.BOOL
        hwnds: list[int] = []

        @callback_type
        def collect(hwnd, _lparam):
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if int(pid.value) not in owned_pids:
                return True
            cls = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(hwnd, cls, len(cls))
            if cls.value.startswith("Chrome_WidgetWin_"):
                hwnds.append(hwnd)
            return True

        user32.EnumWindows(collect, 0)
        shown = False
        for hwnd in hwnds:
            # SW_SHOWNOACTIVATE: display without activating; HWND_BOTTOM keeps
            # the user's foreground window and other applications unobscured.
            user32.ShowWindow(hwnd, 4)
            flags = 0x0001 | 0x0002 | 0x0010 | 0x0040  # NOSIZE|NOMOVE|NOACTIVATE|SHOWWINDOW
            shown = bool(user32.SetWindowPos(hwnd, 1, 0, 0, 0, 0, flags)) or shown
        return shown
    except Exception as exc:
        logging.getLogger(__name__).warning("Cannot show background Chrome: %s", exc)
        return False


@contextmanager
def managed_chrome_profile(
    profile_dir, account_id: int, headless: bool = False,
    extra_args: list | None = None, *, preempt_manual: bool = True,
    background_window: bool = False,
):
    # Управляет app-owned Chrome-профилем, preempt-ит manual lease для automation и гарантирует cleanup.
    from playwright.sync_api import sync_playwright
    from full_cycle_app.browser.sessions import ManualChromeSessionRegistry
    from full_cycle_app.browser.profiles import (
        ProfileInUseError,
        acquire_profile,
        ensure_fresh_profile,
        release_profile,
        write_profile_marker,
    )
    normalize_playwright_browser_path()
    args = _chrome_launch_args(extra_args)
    quiet_visible_launch = bool(background_window and not headless and _is_windows())
    if quiet_visible_launch:
        # An occluded automation tab should not be timer-throttled by Chrome.
        for arg in (
            "--start-minimized",
            "--disable-background-timer-throttling",
            "--disable-renderer-backgrounding",
            "--disable-backgrounding-occluded-windows",
        ):
            if arg not in args:
                args.append(arg)
    lease = None
    ctx = None
    owned_chrome_pids: set[int] = set()
    try:
        if preempt_manual and not ManualChromeSessionRegistry.close_for_automation(account_id):
            raise ProfileInUseError("Ручной Chrome этого аккаунта не освобождён для автоматической операции.")
        lease = acquire_profile(profile_dir, account_id)
        ensure_fresh_profile(profile_dir, account_id)
        _mark_chrome_profile_clean(profile_dir)
        with sync_playwright() as playwright:
            ctx = playwright.chromium.launch_persistent_context(
                user_data_dir=str(profile_dir),
                headless=bool(headless),
                channel="chrome",
                args=args,
                viewport={"width": 1200, "height": 850},
            )
            # Snapshot the exact Chrome tree created for this profile. This lets us
            # clean up Chrome background mode even after the visible window is closed.
            roots = _profile_chrome_root_pids(profile_dir)
            owned_chrome_pids = _process_tree_pids(roots)
            write_profile_marker(profile_dir, account_id)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            if quiet_visible_launch:
                # Chrome starts minimized to avoid the initial foreground jump.
                # Reveal the tab after its creation, without activating the app.
                shown = False
                for _ in range(12):
                    if not owned_chrome_pids:
                        owned_chrome_pids = _process_tree_pids(_profile_chrome_root_pids(profile_dir))
                    if _show_owned_chrome_without_activation(owned_chrome_pids):
                        shown = True
                        break
                    time.sleep(0.1)
                if not shown:
                    logging.getLogger(__name__).warning(
                        "Chrome started minimized but its profile window could not be restored without focus"
                    )
            yield ctx, page
    finally:
        if ctx is not None:
            try:
                ctx.close()
            except Exception:
                pass
        # ctx.close() normally owns the shutdown. Installed Chrome can nevertheless
        # keep a background process alive; clean only the process tree for this profile.
        time.sleep(0.15)
        terminate_owned_profile_chrome(profile_dir, owned_chrome_pids)
        _mark_chrome_profile_clean(profile_dir)
        if lease is not None:
            try:
                release_profile(lease)
            except Exception:
                pass
