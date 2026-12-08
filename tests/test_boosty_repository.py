from __future__ import annotations

import sqlite3
from datetime import datetime

from full_cycle_app.boosty.models import BoostySubscriptionLevel
from full_cycle_app.boosty.service import BoostyPlanningService
from full_cycle_app.storage.store import ProjectStore


def _seed_project(store: ProjectStore) -> tuple[int, int]:
    with store._lock:
        cur = store._conn.execute(
            """
            INSERT INTO projects(rulate_book_id, rulate_url, title_ru)
            VALUES (777, 'https://tl.rulate.ru/book/777', 'Тестовая книга')
            """
        )
        project_id = int(cur.lastrowid)
        cur = store._conn.execute(
            """
            INSERT INTO project_sources(project_id, source_book_id, source_url, domain, external_book_id, toc_count)
            VALUES (?, 1, 'https://example.test/book', 'example.test', '1', 3)
            """,
            (project_id,),
        )
        source_id = int(cur.lastrowid)
        for index in range(1, 4):
            title = f"Глава {index}"
            body = "текст " * 12
            translated = f"{title}\n\n{body}"
            store._conn.execute(
                """
                INSERT INTO source_chapters(
                    project_source_id, chapter_index, chapter_title, translated_html,
                    translated_text, translated_text_len, translation_status
                ) VALUES (?, ?, ?, ?, ?, ?, 'translated')
                """,
                (source_id, index, title, f"<h2>{title}</h2><p>{body}</p>", translated, len(translated)),
            )
        store._conn.commit()
    return project_id, source_id


def test_boosty_schema_levels_settings_and_plan_persistence(tmp_path):
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        project_id, source_id = _seed_project(store)
        account = store.ensure_boosty_account(
            creator_slug="ranobemen",
            profile_dir=tmp_path / "boosty_profile",
        )
        assert account["auth_status"] == "new"
        store.set_boosty_account_auth_status(account["id"], "auth_required")
        assert store.get_boosty_account(account["id"])["auth_status"] == "auth_required"
        store.set_boosty_account_auth_status(account["id"], "authorized")
        assert store.get_boosty_account(account["id"])["auth_status"] == "authorized"
        levels = store.replace_boosty_subscription_levels(
            account_id=account["id"],
            levels=[
                BoostySubscriptionLevel("Подарок", "от 100 ₽", sort_order=0),
                BoostySubscriptionLevel("Мистическая Сфера", "от 700 ₽", sort_order=1),
            ],
        )
        assert [row["name"] for row in levels] == ["Подарок", "Мистическая Сфера"]

        selected_level_id = next(row["id"] for row in levels if row["name"] == "Мистическая Сфера")
        first_publish = datetime(2026, 9, 10, 18, 0)
        settings = store.save_boosty_project_settings(
            project_id=project_id,
            account_id=account["id"],
            start_chapter_index=1,
            first_part_number=21,
            subscription_level_id=selected_level_id,
            first_publish_at=first_publish,
            interval_days=2,
            char_limit=90_000,
        )
        assert settings["first_part_number"] == 21
        assert settings["interval_days"] == 2

        service = BoostyPlanningService(store)
        preview = service.preview_project(
            project_id=project_id,
            account_id=account["id"],
            start_chapter_index=1,
            first_part_number=21,
            first_publish_at=first_publish,
            interval_days=2,
            subscription_level_id=selected_level_id,
            char_limit=90_000,
        )
        saved = service.save_preview(project_id=project_id, posts=preview)
        assert len(saved) == 1
        assert saved[0]["title"] == "Тестовая книга(21)"
        assert saved[0]["first_chapter_index"] == 1
        assert saved[0]["last_chapter_index"] == 3
        assert saved[0]["project_source_id"] == source_id
        assert saved[0]["status"] == "ready"
    finally:
        store.close()
