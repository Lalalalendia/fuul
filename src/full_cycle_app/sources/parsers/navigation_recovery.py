from __future__ import annotations


_NAVIGATION_RACE_MARKERS = (
    "interrupted by another navigation",
    "navigation interrupted by another navigation",
    "execution context was destroyed",
)


def is_navigation_race_error(message: object) -> bool:
    """Return True for transient page-navigation races, not source-domain failures."""
    text = str(message or "").strip().lower()
    return any(marker in text for marker in _NAVIGATION_RACE_MARKERS)


def replace_external_page(ext, *, default_timeout_ms: int = 60_000):
    """Replace only the Playwright page while keeping Chrome/CDP/context alive.

    ``ManagerExternalChromeSession`` is the shared Chrome-session implementation.
    The batch wrapper owns recovery policy, so it swaps the existing's current page
    in-place instead of restarting Chrome after a failed navigation.
    """
    ctx = getattr(ext, "_ctx", None)
    if ctx is None:
        raise RuntimeError("External Chrome context is not ready")

    old_page = getattr(ext, "page", None)
    if old_page is not None:
        try:
            if not old_page.is_closed():
                old_page.close(run_before_unload=False)
        except TypeError:
            try:
                old_page.close()
            except Exception:
                pass
        except Exception:
            pass

    page = ctx.new_page()
    try:
        page.set_default_timeout(max(1_000, int(default_timeout_ms or 60_000)))
    except Exception:
        pass

    # ManagerExternalChromeSession exposes page as a read-only property backed
    # by _page, so the wrapper updates the backing field deliberately.
    setattr(ext, "_page", page)
    return page
