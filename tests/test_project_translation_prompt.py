from pathlib import Path

from full_cycle_app.storage.store import ProjectStore


def _add_project(store: ProjectStore, *, account_id: int, book_id: int) -> int:
    # Создаёт независимый проект для проверки project-local prompt state.
    return store.add_project(
        rulate_book_id=book_id,
        rulate_url=f"https://tl.rulate.ru/book/{book_id}",
        title_ru=f"Книга {book_id}",
        account_id=account_id,
    )


def test_translation_prompt_is_persisted_independently_per_project(tmp_path: Path) -> None:
    # Проверяет, что выбор промпта одного проекта не меняет prompt другого проекта.
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        account_id = store.add_account(login="owner", site_user_id=7101)
        first = _add_project(store, account_id=account_id, book_id=171001)
        second = _add_project(store, account_id=account_id, book_id=171002)

        assert store.get_project_translation_prompt(first) == {"name": "", "text": ""}
        store.save_project_translation_prompt(first, name="preset:Литературный", text="PROMPT A")
        store.save_project_translation_prompt(second, name="__custom__", text="PROMPT B")

        assert store.get_project_translation_prompt(first) == {"name": "preset:Литературный", "text": "PROMPT A"}
        assert store.get_project_translation_prompt(second) == {"name": "__custom__", "text": "PROMPT B"}
    finally:
        store.close()
