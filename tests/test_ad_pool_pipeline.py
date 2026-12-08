from __future__ import annotations

from full_cycle_app.advertising.block import build_ad_block
from full_cycle_app.common.diagnostics import DiagnosticsStore
from full_cycle_app.storage.store import ProjectStore


def test_publish_and_existing_chapter_refresh_use_the_same_new_pool(tmp_path, monkeypatch):
    # Disable only browser-thread execution; run both real controllers and their DB preparation.
    from full_cycle_app.publishing.controller import PublishRequest, PublisherController
    from full_cycle_app.publishing.worker import VisualChapterUploadWorker
    from full_cycle_app.advertising.maintenance import ChapterAdMaintenanceController, ChapterAdMaintenanceWorker
    monkeypatch.setattr(VisualChapterUploadWorker, "start", lambda self: None)
    monkeypatch.setattr(ChapterAdMaintenanceWorker, "start", lambda self: None)
    store = ProjectStore(tmp_path / "projects.sqlite3")
    diagnostics = DiagnosticsStore(tmp_path / "diagnostics.sqlite3")
    try:
        aid = store.add_account(login="pipeline", site_user_id=1)
        pids = []
        for rid in (500, 1000, 1001, 100):
            pid = store.add_project(account_id=aid, rulate_book_id=rid, title_ru=f"Полное {rid}",
                                    rulate_url=f"https://tl.rulate.ru/book/{rid}")
            store.update_project_cover(pid, f"https://img.example/{rid}.jpg")
            pids.append(pid)
        owner, boundary, excluded, tagged = pids
        store.save_account_ad_settings(aid, pool_mode="new", min_book_id=1000, project_changes=[
            {"id": tagged, "ads_is_new": True, "ad_title": "Краткое"},
            {"id": excluded, "ads_new_excluded": True},
        ])
        source_id = store.add_or_update_source(project_id=owner, source_book_id=1,
            source_url="https://101kks.com/book/1.html", domain="101kks.com", external_book_id="1", toc_count=1)
        store.save_source_chapters(project_source_id=source_id, chapters=[
            {"chapter_index": 1, "chapter_title": "第一章", "source_text": "甲", "parse_status": "saved"},
        ])
        store.save_chapter_translations(project_source_id=source_id, translations=[
            {"chapter_index": 1, "translated_html": "<p>Текст перевода.</p>", "translated_text": "Текст перевода."},
        ])
        publisher = PublisherController(project_store=store, diagnostics=diagnostics)
        publisher.start(PublishRequest(project_id=owner, project_source_id=source_id, account_id=aid,
                                       chapter_indexes=(1,), subscription=False))
        publish_pool = publisher._worker._ad_pool
        assert {row["id"] for row in publish_pool} == {boundary, tagged}
        url = "https://tl.rulate.ru/book/500/777"
        expected_html, expected_chosen = build_ad_block(publish_pool, seed_text=url)
        assert "Краткое" in expected_html and "Полное 100<" not in expected_html
        store.replace_rulate_chapter_snapshot(owner, [
            {"rulate_chapter_id": 777, "chapter_url": url, "chapter_title": "Глава 1", "is_delayed": False},
        ])
        maintenance = ChapterAdMaintenanceController(project_store=store)
        result = maintenance.start(project_id=owner, account_id=aid, mode="all")
        assert result["changed"] == 1
        task = maintenance._worker.tasks[0]
        assert task["ad_html"] == expected_html
        assert [row["id"] for row in task["chosen_projects"]] == [row["id"] for row in expected_chosen]
        maintenance._on_item_finished({**task, "action": "replace"})
        assert store.get_project_ad_summary(owner)["mapped_chapters"] == 1
        assert store.get_project_ad_summary(owner)["pending_regen"] == 0
        store.save_project_ad_settings(tagged, ad_title="Другое краткое")
        changed = ChapterAdMaintenanceController(project_store=store)
        changed.start(project_id=owner, account_id=aid, mode="regen")
        assert "Другое краткое" in changed._worker.tasks[0]["ad_html"]
    finally:
        diagnostics.close()
        store.close()
