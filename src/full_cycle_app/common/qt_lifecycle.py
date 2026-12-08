from __future__ import annotations

from typing import Any


_DELETED_QT_OBJECT_MARKERS = ("wrapped c/c++ object", "has been deleted")


def is_deleted_qt_object_error(exc: RuntimeError) -> bool:
    """Return True only for the RuntimeError raised by a deleted PyQt wrapper."""
    text = str(exc or "").strip().lower()
    return all(marker in text for marker in _DELETED_QT_OBJECT_MARKERS)


def qt_call_or_default(obj: object | None, method_name: str, *args: Any, default: Any = None, **kwargs: Any) -> Any:
    """Call a Qt-wrapper method, treating an already deleted C++ object as absent."""
    if obj is None:
        return default
    try:
        method = getattr(obj, str(method_name))
        return method(*args, **kwargs)
    except RuntimeError as exc:
        if is_deleted_qt_object_error(exc):
            return default
        raise


def qt_thread_is_running(worker: object | None) -> bool:
    """Safely query QThread.isRunning even after QObject.deleteLater has fired."""
    return bool(qt_call_or_default(worker, "isRunning", default=False))
