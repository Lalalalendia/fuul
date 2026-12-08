from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class BoostySubscriptionLevel:
    name: str
    price_text: str = ""
    remote_key: str = ""
    sort_order: int = 0


@dataclass(frozen=True)
class BoostyChapterBlock:
    project_source_id: int
    chapter_index: int
    title: str
    body: str
    text: str

    @property
    def char_count(self) -> int:
        return len(self.text)


@dataclass(frozen=True)
class BoostyPlannedPost:
    project_id: int
    account_id: int
    project_source_id: int
    part_number: int
    title: str
    first_chapter_index: int
    last_chapter_index: int
    body_text: str
    char_count: int
    scheduled_at: datetime
    access_mode: str
    subscription_level_id: int | None
    chapters: tuple[BoostyChapterBlock, ...]
