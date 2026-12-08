from source_contracts import read_feature_source
from pathlib import Path

from full_cycle_app.storage.store import ProjectStore


ROOT = Path(__file__).resolve().parents[1]
WORKER = ROOT / "src" / "full_cycle_app" / "rulate" / "chapter_sync.py"
BOOK_SNAPSHOT = ROOT / "src" / "full_cycle_app" / "rulate" / "book_snapshot.py"
CARD = ROOT / "src" / "full_cycle_app" / "projects" / "ui" / "dialogs.py"
MAIN = ROOT / "src" / "full_cycle_app" / "ui" / "main_window" / "window.py"


def _project(store: ProjectStore) -> int:
    # Создаёт минимальный account-owned Rulate project для DB regression tests.
    account_id = store.add_account(login="tester", site_user_id=77, account_url="https://tl.rulate.ru/users/77")
    return store.add_project(
        rulate_book_id=150269,
        rulate_url="https://tl.rulate.ru/book/150269",
        title_ru="Тестовая книга",
        account_id=account_id,
    )


def test_rulate_toc_snapshot_preserves_downloaded_text_and_updates_metadata(tmp_path: Path) -> None:
    # Проверяет site-snapshot semantics: metadata обновляется, а уже скачанный текст той же главы не теряется.
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        project_id = _project(store)
        first = [
            {
                "toc_order": 1,
                "rulate_chapter_id": 101,
                "chapter_number": 1,
                "chapter_title": "Глава 1",
                "chapter_url": "https://tl.rulate.ru/book/150269/101",
                "is_paid": False,
                "is_delayed": False,
                "chapter_status": "3",
            },
            {
                "toc_order": 2,
                "rulate_chapter_id": 102,
                "chapter_number": 2,
                "chapter_title": "Глава 2",
                "chapter_url": "https://tl.rulate.ru/book/150269/102",
                "is_paid": True,
                "is_delayed": True,
                "chapter_status": "3",
            },
        ]
        assert store.replace_rulate_chapter_snapshot(project_id, first, cover_url="https://tl.rulate.ru/i/book/a.jpg") == 2
        store.save_rulate_chapter_text(project_id, 101, "<p>Старый скачанный текст</p>")
        second = [dict(first[0], chapter_title="Глава 1. Новое имя", is_paid=True)]
        assert store.replace_rulate_chapter_snapshot(project_id, second) == 1
        rows = store.list_rulate_chapters(project_id)
        assert len(rows) == 1
        assert rows[0]["rulate_chapter_id"] == 101
        assert rows[0]["chapter_title"] == "Глава 1. Новое имя"
        assert rows[0]["is_paid"] == 1
        assert rows[0]["chapter_html"] == "<p>Старый скачанный текст</p>"
        assert rows[0]["sync_status"] == "synced"
        project = store.get_project(project_id)
        assert project["rulate_chapter_count"] == 1
        assert project["cover_url"] == "https://tl.rulate.ru/i/book/a.jpg"
    finally:
        store.close()


def test_rulate_sync_counts_do_not_read_or_decode_chapter_payload(tmp_path: Path) -> None:
    # Проверяет компактный count-path для карточки после успешного и ошибочного text fetch.
    store = ProjectStore(tmp_path / "projects.sqlite3")
    try:
        project_id = _project(store)
        store.replace_rulate_chapter_snapshot(
            project_id,
            [
                {"rulate_chapter_id": 101, "chapter_url": "https://tl.rulate.ru/book/150269/101"},
                {"rulate_chapter_id": 102, "chapter_url": "https://tl.rulate.ru/book/150269/102"},
            ],
        )
        store.save_rulate_chapter_text(project_id, 101, "<p>ok</p>")
        store.mark_rulate_chapter_text_failed(project_id, 102, "boom")
        assert store.rulate_sync_counts(project_id) == {"total": 2, "synced": 1, "failed": 1}
    finally:
        store.close()


def test_rulate_sync_worker_preserves_old_toc_and_text_collection_boundaries() -> None:
    # Защищает перенос donor flow: chapter_row TOC, shared profile и multi-fragment div.text fetch.
    source = read_feature_source(WORKER)
    snapshot_source = read_feature_source(BOOK_SNAPSHOT)
    assert "tr.chapter_row" in snapshot_source
    assert "managed_browser_profile" in source
    assert "headless=False" in source
    assert "headless=True" in source
    assert "div.text" in source
    assert "div.chic-pages a" in source
    assert "await fetch(url)" in source
    assert "Редактировать перевод" in source
    assert "textarea.cke_source" in source


def test_project_card_exposes_separate_rulate_toc_text_and_stop_actions() -> None:
    # Проверяет explicit two-step UI вместо смешивания Rulate mirror с source parser TOC.
    source = read_feature_source(CARD)
    assert 'QPushButton("🔄 Собрать оглавление")' in source
    assert 'QPushButton("📥 Собрать тексты")' in source
    assert 'QPushButton("⏹ Стоп Rulate")' in source
    assert "rulate_toc_sync_requested" in source
    assert "rulate_text_sync_requested" in source
    assert "set_rulate_sync_counts" in source


def test_main_window_keeps_rulate_sync_separate_from_source_and_publisher_workers() -> None:
    # Проверяет отдельный Rulate worker boundary и запрет параллельного использования pipeline/browser profile.
    source = read_feature_source(MAIN)
    assert "RulateChapterSyncWorker" in source
    assert "_start_rulate_sync" in source
    assert "Сначала завершите source-операцию" in source
    assert "Сначала завершите Gemini Translator" in source
    assert "Сначала завершите выкладку" in source
