from __future__ import annotations

import math
from dataclasses import dataclass, field

from full_cycle_app.translation.api_keys import is_valid_gemini_api_key
from full_cycle_app.translation.gemini.api import config as api_config


def usable_gemini_keys(settings_manager, model_name: str) -> list[str]:
    """Return every structurally valid, currently non-exhausted Gemini key for a model."""
    model = dict(api_config.all_models().get(str(model_name or "")) or {})
    model_id = str(model.get("id") or "")
    result: list[str] = []
    seen: set[str] = set()
    for info in settings_manager.load_key_statuses() or []:
        if str(info.get("provider") or "gemini").lower() != "gemini":
            continue
        key = str(info.get("key") or "").strip()
        if not key or key in seen or not is_valid_gemini_api_key(key):
            continue
        if not getattr(settings_manager, "is_key_auth_usable", lambda _info: True)(info):
            continue
        if model_id and settings_manager.is_key_limit_active(info, model_id):
            continue
        seen.add(key)
        result.append(key)
    return result


@dataclass
class AdaptiveKeySpendPlanner:
    """Adaptive chapter-wave planner for consuming the useful remainder of a key pool.

    The planner deliberately does not know anything about Qt or the translation engine.  A caller
    supplies the current remaining provider-request budget after every wave.  Successful waves grow
    1.5x (10 -> 15 -> 23 ...); noisy waves hold/shrink.  Capacity always wins over growth.
    """

    chapter_indexes: list[int]
    initial_wave_size: int = 10
    max_wave_size: int = 60
    estimated_requests_per_chapter: float = 1.0
    safety_ratio: float = 0.90
    pending: list[int] = field(init=False)
    deferred: list[int] = field(default_factory=list, init=False)
    wave_number: int = field(default=0, init=False)
    next_wave_size: int = field(init=False)
    completed_count: int = field(default=0, init=False)
    failed_attempts: int = field(default=0, init=False)
    retried_deferred: bool = field(default=False, init=False)

    def __post_init__(self) -> None:
        self.pending = sorted({int(v) for v in self.chapter_indexes if int(v or 0) > 0})
        self.initial_wave_size = max(1, int(self.initial_wave_size or 10))
        self.max_wave_size = max(self.initial_wave_size, int(self.max_wave_size or 60))
        self.next_wave_size = self.initial_wave_size
        try:
            self.estimated_requests_per_chapter = max(0.25, float(self.estimated_requests_per_chapter or 1.0))
        except (TypeError, ValueError):
            self.estimated_requests_per_chapter = 1.0
        try:
            self.safety_ratio = min(1.0, max(0.50, float(self.safety_ratio or 0.90)))
        except (TypeError, ValueError):
            self.safety_ratio = 0.90

    @property
    def remaining_count(self) -> int:
        return len(self.pending) + len(self.deferred)

    def _activate_deferred_retry_if_needed(self) -> None:
        if self.pending or not self.deferred or self.retried_deferred:
            return
        self.pending = list(dict.fromkeys(self.deferred))
        self.deferred.clear()
        self.retried_deferred = True
        self.next_wave_size = min(self.initial_wave_size, max(1, len(self.pending)))

    def next_wave(self, remaining_requests: int | None) -> list[int]:
        self._activate_deferred_retry_if_needed()
        if not self.pending:
            return []
        target = min(self.max_wave_size, max(1, int(self.next_wave_size or 1)), len(self.pending))
        if remaining_requests is not None:
            remaining = max(0, int(remaining_requests or 0))
            if remaining <= 0:
                return []
            request_limited = int(math.floor((remaining * self.safety_ratio) / self.estimated_requests_per_chapter))
            # Spend the tail too: if a provider slot remains, allow one last chapter attempt.
            request_limited = max(1, request_limited)
            target = min(target, request_limited)
        wave = self.pending[:target]
        del self.pending[:target]
        self.wave_number += 1
        return wave

    def record_wave(
        self,
        attempted_indexes: list[int],
        missing_indexes: list[int],
        *,
        before_remaining_requests: int | None,
        after_remaining_requests: int | None,
    ) -> dict:
        attempted = [int(v) for v in attempted_indexes if int(v or 0) > 0]
        missing_set = {int(v) for v in missing_indexes if int(v or 0) > 0}
        succeeded = [value for value in attempted if value not in missing_set]
        self.completed_count += len(succeeded)
        self.failed_attempts += len(missing_set)
        for value in attempted:
            if value in missing_set and value not in self.deferred:
                self.deferred.append(value)

        consumed: int | None = None
        if before_remaining_requests is not None and after_remaining_requests is not None:
            consumed = max(0, int(before_remaining_requests) - int(after_remaining_requests))
            if succeeded and consumed > 0:
                observed = consumed / len(succeeded)
                # Smooth one noisy wave rather than letting it completely determine the next one.
                self.estimated_requests_per_chapter = max(
                    0.25,
                    self.estimated_requests_per_chapter * 0.55 + observed * 0.45,
                )

        ratio = (len(succeeded) / len(attempted)) if attempted else 0.0
        if ratio >= 0.90:
            grown = int(math.ceil(max(1, len(attempted)) * 1.5))
            self.next_wave_size = min(self.max_wave_size, max(self.next_wave_size + 1, grown))
        elif ratio >= 0.60:
            self.next_wave_size = min(self.max_wave_size, max(1, len(attempted)))
        else:
            self.next_wave_size = max(1, int(math.floor(max(1, len(attempted)) * 0.60)))

        return {
            "attempted": len(attempted),
            "succeeded": len(succeeded),
            "missing": len(missing_set),
            "consumed_requests": consumed,
            "requests_per_chapter": self.estimated_requests_per_chapter,
            "next_wave_size": self.next_wave_size,
            "remaining_chapters": self.remaining_count,
        }
