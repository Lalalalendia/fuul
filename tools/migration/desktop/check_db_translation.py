"""Seed original Python schema and verify actual recorded-provider DB roundtrip."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[3]
TEXT = "原文第一段。\n原文第二段。"


def seed(root):
    os.environ["FULL_CYCLE_DATA_DIR"] = str(root)
    from full_cycle_app.storage.store import ProjectStore
    from full_cycle_app.translation.epub_bridge import describe_source_chapters

    db = root / "projects.sqlite3"
    store = ProjectStore(db)
    try:
        account = store.add_account(login="fixture-translator", site_user_id=900000001)
        project = store.add_project(rulate_book_id=900001, rulate_url="https://tl.rulate.ru/book/900001",
                                    title_ru="Fixture", account_id=account, rulate_chapter_count=3)
        source = store.add_or_update_source(project_id=project, source_book_id=900002,
                    source_url="file:///reference/book.txt", domain="file",
                    external_book_id="fixture-source", toc_count=3)
        store.save_source_chapters(project_source_id=source, chapters=[
            {"chapter_index":i,"chapter_title":"第一章","chapter_url":f"file:///reference/{i}.txt",
             "source_text":TEXT if i == 2 else "raw source", "parse_status":"saved"}
            for i in (1, 2, 3)])
        store.save_chapter_translation_edit(project_source_id=source, chapter_index=3,
                                             translated_html="<p>Protected</p>", translated_text="Protected")
    finally:
        store.close()
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE source_chapters SET normalized_source_text=?,normalized_text_len=?, "
                     "edited_source_text=?,edited_text_len=?,edited_at='2026-01-01' "
                     "WHERE project_source_id=? AND chapter_index=1",
                     ("other normalization",len("other normalization"),TEXT,len(TEXT),source))
    with closing(sqlite3.connect(db)) as conn:
        conn.row_factory = sqlite3.Row
        before = [dict(row) for row in conn.execute(
            "SELECT * FROM source_chapters WHERE project_source_id=? ORDER BY chapter_index", (source,))]
    assert before[0]["edited_text_len"] == len(TEXT)
    described = describe_source_chapters([before[0]])["OEBPS/chapters/chapter_000001.xhtml"]
    (root / "expected.json").write_text(json.dumps({"account":account,"project":project,"source":source,
            "source_hash":described["source_hash"],"xhtml":described["xhtml"]},ensure_ascii=False),encoding="utf-8")
    (root / ".fuul-test-profile").write_bytes(b"disposable\n")
    return source, before, described


def verify(root, source, before, described):
    with closing(sqlite3.connect(root / "projects.sqlite3")) as conn:
        conn.row_factory = sqlite3.Row
        after = [dict(row) for row in conn.execute(
            "SELECT * FROM source_chapters WHERE project_source_id=? ORDER BY chapter_index",(source,))]
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert after[0]["translation_status"] == "translated"
    assert after[0]["translation_source_hash"] == described["source_hash"]
    assert after[0]["translation_quality_status"] == "deterministic_accepted"
    assert after[0]["translation_revision_id"] > 0
    assert "Герой вошёл в комнату." in after[0]["translated_text"]
    assert "За окном наступил вечер." in after[0]["translated_text"]
    assert after[0]["translation_edited_at"] == before[0]["translation_edited_at"]
    for field in ("source_text","normalized_source_text","edited_source_text","publish_status","rulate_chapter_id"):
        assert after[0][field] == before[0][field]
    assert after[1]["translated_text"] == before[1]["translated_text"]
    assert after[1]["edited_source_text"] == "changed source"
    assert after[2] == before[2]
    project = json.loads((root / "expected.json").read_text(encoding="utf-8"))["project"]
    canonical = root / f"gemini/projects/project_{project}/translation_quality.sqlite"
    assert canonical.is_file()
    with closing(sqlite3.connect(canonical)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM translation_revisions").fetchone()[0] == 1
        revision = after[0]["translation_revision_id"]
        assert conn.execute("SELECT quality_status FROM translation_revisions WHERE revision_id=?",
                            (revision,)).fetchone() == ("deterministic_accepted",)
        assert conn.execute("SELECT COUNT(*) FROM translation_alignment_edges WHERE revision_id=?",
                            (revision,)).fetchone()[0] > 0
    assert (root / ".fuul-translation-db-one/queue_snapshot.db").is_file()
    assert len(list((root / "db_backups").glob("db_m08_*.zip"))) == 1
    print("PASS original SQLite schema, accepted translation, unchanged protected target and retained queue")


def main():
    with tempfile.TemporaryDirectory(prefix="fuul-native-db-translation-") as temp:
        root = Path(temp).resolve()
        source, before, described = seed(root)
        env = {**os.environ, "FUUL_DB_TRANSLATION_FIXTURE":str(root)}
        subprocess.run(["cargo","+1.100.1","test","--manifest-path",str(ROOT / "rust/Cargo.toml"),
                        "--locked","-p","fuul-application-core","--lib",
                        "chapter_primary::tests::database_bridge::database_epub_translation_and_guarded_import",
                        "--","--ignored","--exact","--nocapture"],env=env,check=True,timeout=420)
        verify(root,source,before,described)


if __name__ == "__main__":
    main()
