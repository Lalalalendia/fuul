from __future__ import annotations

from full_cycle_app.quality.service import QcService


def _chapter(chapter_id: int, body: str) -> dict:
    return {
        "id": chapter_id,
        "chapter_no": chapter_id,
        "title": f"Глава {chapter_id}",
        "body": body,
    }


def test_n21_global_boilerplate_flags_lines_repeated_across_book() -> None:
    repeated = "Подпишитесь на канал переводчика, чтобы не пропустить новые главы романа."
    chapters = [
        _chapter(i, f"Уникальное содержание главы {i}.\n{repeated}\nЕщё уникальная строка номер {i}.")
        for i in range(1, 6)
    ]

    result = QcService().run_project_checks(chapters)
    assert set(result) == {1, 2, 3, 4, 5}
    for chapter_id in result:
        patch = result[chapter_id]
        assert "global_boilerplate" in patch["flags"]
        issue = next(issue for issue in patch["issues"] if issue.get("key") == "global_boilerplate")
        assert issue.get("hit") == repeated.casefold()
        assert issue.get("chapters") == 5
        assert issue.get("share") == 1.0


def test_n21_global_boilerplate_ignores_one_off_lines() -> None:
    chapters = [
        _chapter(1, "Очень длинная уникальная строка, которая встречается только в первой главе."),
        _chapter(2, "Другая длинная уникальная строка, которая встречается только во второй главе."),
        _chapter(3, "Третья длинная уникальная строка, которая больше нигде не встречается в книге."),
        _chapter(4, "Четвертая длинная уникальная строка, которая тоже существует только один раз."),
    ]
    result = QcService().run_project_checks(chapters)
    assert all("global_boilerplate" not in patch.get("flags", []) for patch in result.values())
