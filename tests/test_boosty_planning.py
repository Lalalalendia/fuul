from __future__ import annotations

from datetime import datetime

from full_cycle_app.boosty.builder import build_post_plan, pack_chapters


def _row(index: int, body_len: int) -> dict:
    title = f"Глава {index}"
    body = "x" * body_len
    return {
        "chapter_index": index,
        "chapter_title": title,
        "translated_html": f"<h2>{title}</h2><p>{body}</p>",
        "translated_text": f"{title}\n\n{body}",
        "translation_status": "translated",
    }


def test_pack_chapters_never_splits_chapter_and_respects_limit():
    rows = [_row(1, 40), _row(2, 40), _row(3, 40)]
    parts = pack_chapters(rows, project_source_id=7, char_limit=110)

    assert [[c.chapter_index for c in part] for part in parts] == [[1, 2], [3]]
    assert all(len("\n\n\n".join(c.text for c in part)) <= 110 for part in parts)


def test_build_post_plan_uses_manual_part_number_and_cadence():
    rows = [_row(301, 35), _row(302, 35), _row(303, 35)]
    first = datetime(2026, 9, 10, 18, 0)
    posts = build_post_plan(
        project_id=5,
        account_id=1,
        project_source_id=9,
        book_title="Эпоха опустошения:в начале вылупляется феникс",
        chapter_rows=rows,
        first_part_number=21,
        first_publish_at=first,
        interval_days=2,
        subscription_level_id=3,
        char_limit=80,
    )

    assert [post.part_number for post in posts] == [21, 22, 23]
    assert [post.title for post in posts] == [
        "Эпоха опустошения:в начале вылупляется феникс(21)",
        "Эпоха опустошения:в начале вылупляется феникс(22)",
        "Эпоха опустошения:в начале вылупляется феникс(23)",
    ]
    assert [post.scheduled_at.day for post in posts] == [10, 12, 14]


def test_boosty_builder_falls_back_to_html_title_when_plain_text_has_no_title():
    rows = [{
        "chapter_index": 7,
        "chapter_title": "第7章",
        "translated_html": "<h2>Глава 7. Верный заголовок</h2><p>Тело перевода.</p>",
        "translated_text": "Тело перевода.",
        "translation_status": "translated",
    }]
    parts = pack_chapters(rows, project_source_id=3, char_limit=90_000)
    assert len(parts) == 1
    block = parts[0][0]
    assert block.title == "Глава 7. Верный заголовок"
    assert block.body == "Тело перевода."
