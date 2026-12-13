"""Create a disposable legacy-schema database and exercise the real Rust append path."""
import argparse
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer

from comparison import Fixture

ROOT = Path(__file__).resolve().parents[3]
SITES = ("69shuba", "101kanshu", "101kks")


def make_database(root, path, origin):
    home = root / "home"
    home.mkdir()
    variables = {
        "HOME": str(home), "USERPROFILE": str(home),
        "LOCALAPPDATA": str(home / "local"), "APPDATA": str(home / "roaming"),
        "FULL_CYCLE_DATA_DIR": str(root / "isolated" / "data"),
    }
    previous = {key: os.environ.get(key) for key in variables}
    os.environ.update(variables)
    sys.path.insert(0, str(ROOT / "src"))
    try:
        from full_cycle_app.storage.store import ProjectStore
        store = ProjectStore(path)
        try:
            account = store.add_account(login="fixture", site_user_id=1001)
            ids = []
            for number, name in enumerate(SITES, 1):
                project = store.add_project(
                    rulate_book_id=number, rulate_url=f"https://example.test/book/{number}",
                    title_ru=f"Fixture {name}", account_id=account,
                )
                url = f"{origin}/source/{name}"
                source = store.add_or_update_source(
                    project_id=project, source_book_id=number, source_url=url,
                    domain=f"{name}.com", external_book_id=str(number), toc_count=9,
                )
                store.save_source_chapters(project_source_id=source, chapters=[
                    {"chapter_index":i, "chapter_title":f"Old {i}",
                     "chapter_url":f"{url}/{i}", "source_text":f"Old text {i}" if i < 4 else "",
                     "parse_status":"saved" if i < 4 else "failed",
                     "parse_error":"" if i < 4 else "original failure"}
                    for i in range(1, 5)
                ])
                store.save_source_chapter_edit(
                    project_source_id=source, chapter_index=1, edited_text="Keep edited original"
                )
                store.save_chapter_translations(project_source_id=source, translations=[
                    {"chapter_index":1, "translated_html":"<p>Keep translation</p>",
                     "translated_text":"Keep translation"},
                    {"chapter_index":2, "translated_html":"<p>Keep denied chapter</p>",
                     "translated_text":"Keep denied chapter"},
                ])
                ids.append(source)
            return ids
        finally:
            store.close()
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def old_rows(path):
    with closing(sqlite3.connect(path)) as conn:
        return (
            conn.execute("SELECT * FROM source_chapters WHERE chapter_index <= 4 ORDER BY project_source_id,chapter_index").fetchall(),
            conn.execute("SELECT * FROM project_sources ORDER BY id").fetchall(),
        )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--worker", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="fuul-browser-store-") as directory:
        root = Path(directory)
        path = root / "projects.sqlite3"
        (root / ".fuul-test-profile").write_bytes(b"disposable\n")
        with ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            origin = f"http://127.0.0.1:{server.server_port}"
            try:
                ids = make_database(root, path, origin)
                before = old_rows(path)
                assert len(before[0]) == 12
                subprocess.run(
                    [str(args.binary.resolve()), str(args.worker.resolve()), origin,
                     str(path), *map(str, ids)], check=True, timeout=160,
                )
                assert old_rows(path) == before
                with closing(sqlite3.connect(path)) as conn:
                    assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
                    assert conn.execute("SELECT COUNT(*) FROM source_chapters").fetchone() == (18,)
                print("PASS independent SQLite readback: 12 unchanged rows, 6 added, source metadata unchanged")
            finally:
                server.shutdown()
                thread.join()


if __name__ == "__main__":
    main()
