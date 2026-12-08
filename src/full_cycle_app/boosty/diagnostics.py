"""Local, content-free structured diagnostics for Boosty automation.

Each upload/form-test run has its own JSONL log under data/logs/boosty.
Never persist post bodies, profile cookies, credentials or browser HTML here.
"""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
from threading import Lock
from uuid import uuid4

_ALLOWED_FIELDS = {
    "account_id", "project_id", "post_id", "part_number", "post_count", "position",
    "total", "body_chars", "lines", "blocks", "stage", "elapsed_ms", "status",
    "error_type", "error_message", "url", "uploaded", "failed", "remaining",
    "stop_requested", "expected_blocks", "actual_blocks", "first_mismatch",
    "tag_applied", "access_mode", "scheduled", "mode", "result",
}


def boosty_logs_dir(db_path: str | Path) -> Path:
    return Path(db_path).resolve().parent / "logs" / "boosty"


def latest_boosty_log(db_path: str | Path) -> Path | None:
    root = boosty_logs_dir(db_path)
    if not root.is_dir():
        return None
    logs = list(root.glob("boosty_*.jsonl"))
    return max(logs, key=lambda item: item.stat().st_mtime_ns) if logs else None


def _safe_error(error: str) -> str:
    """Make browser/Playwright failures useful without writing credential URLs."""
    value = str(error or "").splitlines()[0][:350]
    value = re.sub(r"https?://\S+", "[url]", value)
    value = re.sub(r"(?i)(token|password|authorization|cookie|secret)\s*[:=]\s*\S+", r"\1=[redacted]", value)
    return value


class BoostyRunJournal:
    """Append-only, per-operation journal safe to write from a QThread."""

    def __init__(self, db_path: str | Path, *, mode: str, account_id: int, project_id: int):
        directory = boosty_logs_dir(db_path)
        directory.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
        self.path = directory / f"boosty_{timestamp}_{uuid4().hex[:10]}.jsonl"
        self._lock = Lock()
        self.record("run_started", mode=mode, account_id=account_id, project_id=project_id)

    def record(self, event: str, **details) -> None:
        payload = {
            "time": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "event": re.sub(r"[^a-z0-9_]", "_", str(event).lower())[:64],
        }
        for key, value in details.items():
            if key not in _ALLOWED_FIELDS or value is None:
                continue
            if key == "error_message":
                value = _safe_error(value)
            elif key == "url":
                # Callers may only log a canonical post permalink, never query strings.
                from .manager import canonical_boosty_post_url
                try:
                    value = canonical_boosty_post_url(str(value))
                except ValueError:
                    continue
            elif isinstance(value, (bool, int, float)):
                pass
            else:
                value = str(value)[:90]
            payload[key] = value
        with self._lock:
            with self.path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")


__all__ = ["BoostyRunJournal", "boosty_logs_dir", "latest_boosty_log"]
