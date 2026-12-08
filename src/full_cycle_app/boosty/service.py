from __future__ import annotations

from datetime import datetime
from dataclasses import replace
from pathlib import Path
from typing import Any

from .builder import DEFAULT_POST_CHAR_LIMIT, build_post_plan


class BoostyPlanningService:
    def __init__(self, store):
        self.store = store

    def preview_project(
        self,
        *,
        project_id: int,
        account_id: int,
        start_chapter_index: int,
        first_part_number: int,
        first_publish_at: datetime,
        interval_days: int,
        subscription_level_id: int | None,
        access_mode: str = "subscribers",
        char_limit: int = DEFAULT_POST_CHAR_LIMIT,
        end_chapter_index: int | None = None,
        max_chapters_per_part: int | None = None,
    ) -> list:
        project = self.store.get_project(project_id)
        if not project:
            raise ValueError("Проект не найден")
        if int(start_chapter_index) <= 0:
            raise ValueError("Номер первой главы должен быть больше нуля")
        source = self.store.get_boosty_project_source(project_id, start_chapter_index=start_chapter_index)
        from .ready_text import rulate_ready_chapters
        # Local edits win on overlap, but a partly populated translation source
        # must not silently hide additional ready chapters in the Rulate snapshot.
        source_id = int(source["id"]) if source else 0
        source_rows = self.store.list_boosty_ready_chapters(
            project_source_id=source_id, start_chapter_index=start_chapter_index,
        ) if source_id else []
        snapshot_rows = self.store.list_boosty_rulate_chapters(project_id)
        rulate_rows = rulate_ready_chapters(
            snapshot_rows, start_chapter_index=start_chapter_index,
        ) if snapshot_rows else []
        by_index = {int(row["chapter_index"]): dict(row) for row in rulate_rows}
        for alternate in self.store.list_sources(project_id):
            alt_id = int(alternate.get("id") or 0)
            if alt_id <= 0 or alt_id == source_id:
                continue
            for row in self.store.list_boosty_ready_chapters(
                project_source_id=alt_id, start_chapter_index=start_chapter_index,
            ):
                by_index.setdefault(int(row["chapter_index"]), dict(row))
        for row in source_rows:
            by_index[int(row["chapter_index"])] = dict(row)
        if end_chapter_index is not None:
            end = int(end_chapter_index)
            if end < int(start_chapter_index):
                raise ValueError("Последняя глава меньше первой")
            by_index = {k: v for k, v in by_index.items() if k <= end}
            if int(start_chapter_index) not in by_index:
                raise ValueError("Начальная глава отсутствует в готовом тексте книги")
        if not by_index:
            raise ValueError(
                "Нет готового русского текста начиная с указанной главы. "
                "Нажмите «Готовые главы из файла» или сначала получите их на Rulate."
            )
        rows = [by_index[index] for index in sorted(by_index)]
        indexes = sorted(by_index)
        gaps = [(left, right) for left, right in zip(indexes, indexes[1:]) if right > left + 1]
        if gaps:
            first_missing = gaps[0][0] + 1
            raise ValueError(
                f"Пропущена готовая глава {first_missing} между {gaps[0][0]} и {gaps[0][1]}. "
                "Очередь не создаётся с молчаливыми пропусками: проверьте файл/список или "
                "установите начальную главу после разрыва."
            )
        # Preview is read-only. If the text exists only in a Rulate snapshot,
        # postpone creating the synthetic file source until the user saves.
        return build_post_plan(
            project_id=project_id,
            account_id=account_id,
            project_source_id=source_id,
            book_title=str(project.get("title_ru") or ""),
            chapter_rows=rows,
            first_part_number=first_part_number,
            first_publish_at=first_publish_at,
            interval_days=interval_days,
            access_mode=access_mode,
            subscription_level_id=subscription_level_id,
            char_limit=char_limit,
            max_chapters_per_part=max_chapters_per_part,
        )

    def save_preview(self, *, project_id: int, posts: list) -> list[dict[str, Any]]:
        if posts and any(int(post.project_source_id) <= 0 for post in posts):
            source_id = self.ensure_file_source(project_id)
            posts = [replace(post, project_source_id=source_id,
                             chapters=tuple(replace(ch, project_source_id=source_id) for ch in post.chapters))
                     if int(post.project_source_id) <= 0 else post for post in posts]
        return self.store.merge_boosty_post_plan(project_id=project_id, posts=posts)

    def ensure_file_source(self, project_id: int) -> int:
        from full_cycle_app.projects.translation_file_import import ensure_imported_translation_source
        source_database_path = Path(self.store.db_path).parent / "source_parser" / "china_projects.db"
        original = self.store.list_sources(project_id)
        source_id = ensure_imported_translation_source(self.store, project_id, source_database_path)
        # Boosty preparation must not switch the main window away from the
        # original web/file source when registering the local queue identity.
        if original and all(int(row["id"]) != source_id for row in original):
            primary_ids = {int(row["id"]) for row in original if row.get("is_primary")}
            with self.store._lock, self.store._conn:
                self.store._conn.execute("UPDATE project_sources SET is_primary = 0 WHERE id = ?", (source_id,))
                self.store._conn.executemany("UPDATE project_sources SET is_primary = 1 WHERE id = ?", [(pid,) for pid in primary_ids])
        return source_id
