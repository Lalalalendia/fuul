from pathlib import Path

import pytest

from full_cycle_app.storage.store import ProjectStore


def test_projects_are_children_of_accounts_and_listed_only_inside_owner(tmp_path: Path) -> None:
    # Проверяет hierarchy account→projects без глобального reassignable project pool.
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        first = store.add_account(login="alpha", site_user_id=101, account_url="https://tl.rulate.ru/users/101")
        second = store.add_account(login="beta", site_user_id=202, account_url="https://tl.rulate.ru/users/202")
        project_a = store.add_project(
            rulate_book_id=1,
            rulate_url="https://tl.rulate.ru/book/1",
            title_ru="A",
            account_id=first,
        )
        project_b = store.add_project(
            rulate_book_id=2,
            rulate_url="https://tl.rulate.ru/book/2",
            title_ru="B",
            account_id=second,
        )
        assert [row["id"] for row in store.list_projects(first)] == [project_a]
        assert [row["id"] for row in store.list_projects(second)] == [project_b]
        assert store.get_project(project_a)["account_login"] == "alpha"
        accounts = {row["login"]: row for row in store.list_accounts()}
        assert accounts["alpha"]["project_count"] == 1
        assert accounts["beta"]["project_count"] == 1
    finally:
        store.close()


def test_project_owner_cannot_be_changed_after_creation(tmp_path: Path) -> None:
    # Фиксирует immutable owner: существующий project нельзя перенести на другой Rulate-аккаунт.
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        first = store.add_account(login="alpha", site_user_id=101)
        second = store.add_account(login="beta", site_user_id=202)
        project_id = store.add_project(
            rulate_book_id=1,
            rulate_url="https://tl.rulate.ru/book/1",
            title_ru="A",
            account_id=first,
        )
        with pytest.raises(ValueError, match="Владелец проекта уже задан"):
            store.assign_project_account(project_id, second)
        assert store.get_project(project_id)["account_id"] == first
    finally:
        store.close()


def test_account_with_projects_cannot_be_deleted(tmp_path: Path) -> None:
    # Не позволяет удалить account container и оставить его проекты сиротами.
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        account_id = store.add_account(login="alpha", site_user_id=101)
        project_id = store.add_project(
            rulate_book_id=1,
            rulate_url="https://tl.rulate.ru/book/1",
            title_ru="A",
            account_id=account_id,
        )
        with pytest.raises(ValueError, match="есть проекты"):
            store.delete_account(account_id)
        assert store.get_project(project_id)["account_id"] == account_id
        assert store.get_account(account_id) is not None
    finally:
        store.close()


def test_new_project_requires_real_account_owner(tmp_path: Path) -> None:
    # Не допускает создание нового project вне account container; account_id=0 остаётся только legacy migration state.
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        with pytest.raises(ValueError, match="выберите Rulate-аккаунт"):
            store.add_project(
                rulate_book_id=1,
                rulate_url="https://tl.rulate.ru/book/1",
                title_ru="A",
                account_id=0,
            )
    finally:
        store.close()
