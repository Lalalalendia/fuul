from source_contracts import read_feature_source
from pathlib import Path

from full_cycle_app.storage.store import ProjectStore
from full_cycle_app.publishing.content import prepare_chapter_for_publish


EDITOR = Path("src/full_cycle_app/translation/ui/editor/window.py")
MAIN_WINDOW = Path("src/full_cycle_app/ui/main_window/window.py")
MAINTENANCE = Path("src/full_cycle_app/publishing/chapter_maintenance.py")


def _make_linked_project(tmp_path: Path) -> tuple[ProjectStore, int, int, int]:
    # Создаёт две переведённые source-главы, каждая из которых однозначно связана со своей старой Rulate-главой.
    store = ProjectStore(tmp_path / "projects.sqlite3")
    account_id = store.add_account(login="bulk-reupload", site_user_id=7001)
    project_id = store.add_project(
        rulate_book_id=7001,
        rulate_url="https://tl.rulate.ru/book/7001",
        title_ru="Bulk",
        account_id=account_id,
    )
    source_id = store.add_or_update_source(
        project_id=project_id,
        source_book_id=1,
        source_url="https://example.com/book/1",
        domain="example.com",
        external_book_id="1",
        toc_count=2,
    )
    store.save_source_chapters(
        project_source_id=source_id,
        chapters=[
            {"chapter_index": 1, "chapter_title": "第1章", "chapter_url": "https://example.com/1", "source_text": "原文一", "parse_status": "saved"},
            {"chapter_index": 2, "chapter_title": "第2章", "chapter_url": "https://example.com/2", "source_text": "原文二", "parse_status": "saved"},
        ],
    )
    store.save_chapter_translations(
        project_source_id=source_id,
        translations=[
            {
                "chapter_index": 1,
                "translated_html": "<h1>Глава 1. Новое имя</h1><p>Первый текст.</p>",
                "translated_text": "Глава 1. Новое имя\nПервый текст.",
                "translation_status": "translated",
                "translation_source_hash": "h1",
                "translation_revision_id": 1,
            },
            {
                "chapter_index": 2,
                "translated_html": "<h1>Глава 2. Второе имя</h1><p>Второй текст.</p>",
                "translated_text": "Глава 2. Второе имя\nВторой текст.",
                "translation_status": "translated",
                "translation_source_hash": "h2",
                "translation_revision_id": 2,
            },
        ],
    )
    store.replace_rulate_chapter_snapshot(
        project_id,
        [
            {
                "toc_order": 1,
                "rulate_chapter_id": 101,
                "chapter_number": 1,
                "chapter_title": "Старое имя 1",
                "chapter_url": "https://tl.rulate.ru/book/7001/101",
                "chapter_status": "3",
            },
            {
                "toc_order": 2,
                "rulate_chapter_id": 102,
                "chapter_number": 2,
                "chapter_title": "Старое имя 2",
                "chapter_url": "https://tl.rulate.ru/book/7001/102",
                "chapter_status": "3",
            },
        ],
    )
    store.add_source_rulate_links(project_id, source_id, [1], [101])
    store.add_source_rulate_links(project_id, source_id, [2], [102])
    return store, account_id, project_id, source_id


def test_bulk_payload_loader_preserves_requested_rulate_order(tmp_path: Path) -> None:
    # Защищает массовую подготовку от N+1 API и не даёт переставить выбранные главы по site TOC вместо user selection.
    store, _account_id, project_id, _source_id = _make_linked_project(tmp_path)
    try:
        payloads = store.get_rulate_chapter_maintenance_payloads(project_id, [102, 101])
        assert [item["rulate_chapter_id"] for item in payloads] == [102, 101]
        assert [item["translated_parts"][0]["chapter_index"] for item in payloads] == [2, 1]
    finally:
        store.close()


def test_reupload_title_comes_from_local_translation_not_remote_snapshot(tmp_path: Path) -> None:
    # Повторяет старый reimport contract: #Chapter_title получает русский title из локального prepared translation.
    store, _account_id, project_id, _source_id = _make_linked_project(tmp_path)
    try:
        payload = store.get_rulate_chapter_maintenance_payload(project_id, 101)
        assert payload is not None
        prepared = prepare_chapter_for_publish(payload["translated_parts"][0])
        assert prepared["title"] == "Глава 1. Новое имя"
        assert "Старое имя 1" not in prepared["title"]
        assert "Новое имя" not in prepared["html"]
        assert "Первый текст." in prepared["html"]
        source = read_feature_source(MAINTENANCE)
        assert "local_title = str(prepared.get(\"title\") or \"\").strip()" in source
        assert "new_title=local_title" in source
    finally:
        store.close()


def test_successful_reupload_refreshes_local_rulate_title_snapshot(tmp_path: Path) -> None:
    # После подтверждённого donor reupload локальный TOC сразу отражает новое имя и body без обязательного полного Rulate sync.
    store, _account_id, project_id, _source_id = _make_linked_project(tmp_path)
    try:
        store.mark_rulate_chapter_reuploaded(
            project_id,
            101,
            chapter_title="Глава 1. Новое имя",
            chapter_html="<p>Первый текст.</p>",
        )
        row = next(item for item in store.list_rulate_chapters(project_id) if int(item["rulate_chapter_id"]) == 101)
        assert row["chapter_title"] == "Глава 1. Новое имя"
        assert row["text_len"] == len("<p>Первый текст.</p>")
    finally:
        store.close()


def test_editor_exposes_extended_row_selection_and_batch_reupload_payload() -> None:
    # Защищает UX: Ctrl/Shift selection в левой таблице передаёт все уникальные Rulate IDs одним action.
    source = read_feature_source(EDITOR)
    assert "QAbstractItemView.SelectionMode.ExtendedSelection" in source
    assert "selectedRows(0)" in source
    assert '"rulate_chapter_ids": rulate_ids' in source
    assert '"chapter_indexes": chapter_indexes' in source
    assert "Текст И название каждой главы будут взяты из локального перевода" in source


def test_main_window_routes_multi_selection_to_one_batch_controller_call() -> None:
    # Не даёт UI снова открыть отдельный Chrome на каждую выбранную главу и сохраняет одиночный delete API.
    source = read_feature_source(MAIN_WINDOW)
    method = source.split("def _run_rulate_chapter_maintenance", 1)[1].split("def _on_chapter_maintenance_log", 1)[0]
    assert "start_reupload_many(" in method
    assert "rulate_chapter_ids=rulate_chapter_ids" in method
    assert 'normalized == "delete" and len(rulate_chapter_ids) != 1' in method
