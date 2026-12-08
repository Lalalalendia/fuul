from __future__ import annotations

from pathlib import Path

from full_cycle_app.storage.store import ProjectStore


def _member(user_id: int | None, login: str, share: float | None, *, creator: bool = False) -> dict:
    return {
        "site_user_id": user_id,
        "login": login,
        "display_name": login,
        "profile_url": f"https://tl.rulate.ru/user/{user_id}" if user_id else "",
        "share_percent": share,
        "share_source": "site" if share is not None else "unknown",
        "is_creator": creator,
        "role": "creator" if creator else "translator",
        "raw_label": login,
    }


def _project(store: ProjectStore, account_id: int, book_id: int) -> int:
    return store.add_project(
        account_id=account_id,
        rulate_book_id=book_id,
        rulate_url=f"https://tl.rulate.ru/book/{book_id}",
        title_ru=f"Book {book_id}",
    )


def test_main_project_row_hides_account_owner_when_collaborators_exist(tmp_path):
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        account_id = store.add_account(login="Atarax", site_user_id=9001)
        project_id = _project(store, account_id, 8101)
        # Creator intentionally points to the collaborator: ownership must come
        # from the account that contains the book, not from /members is_creator.
        store.save_rulate_book_team_snapshot(
            project_id,
            [
                _member(9001, "Atarax", 70, creator=False),
                _member(202, "Alice", 30, creator=True),
            ],
            observed_date="2026-08-29",
        )

        row = store.get_project_list_row(project_id)
        assert row is not None
        visible = list(row["translator_hover_members"])
        assert int(row["translator_team_member_count"]) == 2
        assert [item["login"] for item in visible] == ["Alice"]
        assert visible[0]["share_percent"] == 30.0
    finally:
        store.close()


def test_main_project_row_shows_owner_when_owner_is_only_member(tmp_path):
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        account_id = store.add_account(login="Atarax", site_user_id=9001)
        project_id = _project(store, account_id, 8102)
        store.save_rulate_book_team_snapshot(
            project_id,
            [_member(9001, "Atarax", 100, creator=False)],
            observed_date="2026-08-29",
        )

        row = store.list_projects(account_id)[0]
        visible = list(row["translator_hover_members"])
        assert int(row["translator_team_member_count"]) == 1
        assert [item["login"] for item in visible] == ["Atarax"]
        assert visible[0]["share_percent"] == 100.0
    finally:
        store.close()


def test_account_owner_detection_falls_back_to_login_when_member_has_no_site_id(tmp_path):
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        account_id = store.add_account(login="Atarax", site_user_id=9001)
        project_id = _project(store, account_id, 8103)
        store.save_rulate_book_team_snapshot(
            project_id,
            [
                _member(None, "atarax", 60),
                _member(303, "Bob", 40),
            ],
            observed_date="2026-08-29",
        )

        row = store.get_project_list_row(project_id)
        assert row is not None
        assert [item["login"] for item in row["translator_hover_members"]] == ["Bob"]
    finally:
        store.close()


def test_title_tooltip_includes_translator_lines():
    source = (
        Path(__file__).resolve().parents[1]
        / "src/full_cycle_app/projects/ui/table_model.py"
    ).read_text(encoding="utf-8")
    assert 'parts.extend(_translator_tooltip_lines(row))' in source
    assert 'return [f"Переводчик: {rendered[0]}"]' in source
    assert 'return ["Переводчики:", *(f"• {item}" for item in rendered)]' in source
