"""User-oriented preview smoke: import, real Qt edit, restart, original untouched."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[3]
SUFFIX = ".exe" if os.name == "nt" else ""


def run(args, env, ok=True, timeout=180):
    result = subprocess.run([str(x) for x in args], env=env, capture_output=True,
                            timeout=timeout)
    if (result.returncode == 0) != ok:
        raise AssertionError((args, result.returncode, result.stdout, result.stderr))
    return result


def projects(path):
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute("SELECT * FROM projects ORDER BY id")]


def hashes(root):
    return {path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in root.rglob("*") if path.is_file()}


def stage(gui, bridge, batch, publication, program, env):
    program.mkdir()
    shutil.copy2(gui, program / ("fuul" + SUFFIX))
    shutil.copy2(bridge, program / ("desktop_read_bridge" + SUFFIX))
    shutil.copy2(batch, program / ("fuul_translate_batch" + SUFFIX))
    shutil.copy2(publication, program / ("fuul_publication_lab" + SUFFIX))
    if os.name == "nt":
        deploy = Path(env["QT_SDK"]) / "bin/windeployqt.exe"
        run([deploy, "--release", "--no-translations", program / "fuul.exe"], env, timeout=240)
        assert (program / "platforms/qwindows.dll").is_file()
    (program / "README.txt").write_text(
        "FUUL local preview (internal candidate, not the production release).\n"
        "Extract the complete folder and start fuul.exe (Windows) or ./fuul (Linux).\n"
        "Linux requires system Qt6 Widgets and the platform plugin.\n"
        "Close the old Python application before selecting its data directory.\n"
        "FUUL opens the selected existing profile in place; no full library copy.\n"
        "Do not run the old application at the same time. Local edits affect existing data.\n"
        "Gemini translation still requires separately approved admission.\n"
        "Manual Rulate/Boosty package export is local; live collection, publication, functional parity and updates remain open.\n"
        "Never delete SQLite WAL/SHM/journal files manually.\n",
        encoding="utf-8",
    )


def exercise(program, root, env):
    source = root / "fuul-native-source"
    source.mkdir()
    source_db = source / "projects.sqlite3"
    source_env = {**env, "FULL_CYCLE_DATA_DIR": str(source)}
    run([sys.executable, ROOT / "tools/migration/desktop/seed_gui_fixture.py", source_db], source_env)
    with closing(sqlite3.connect(source_db)) as db:
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()
    # The original application creates its catalog with the frozen schema.
    # Do that only in the synthetic source before its immutable hash oracle.
    from full_cycle_app.sources.china.repository import ChineseProjectsDatabase
    catalog_path = source / "source_parser/china_projects.db"
    catalog_path.parent.mkdir(exist_ok=True)
    ChineseProjectsDatabase(catalog_path).close()
    glossary = source / "gemini/projects/project_1/project_glossary.json"
    glossary.parent.mkdir(parents=True, exist_ok=True)
    glossary.write_text("[]", encoding="utf-8")
    (source / "gemini/settings.json").write_text(json.dumps({
        "api_keys_with_status": [], "custom_prompt": "preserve fixture", "other_setting": 42
    }), encoding="utf-8")
    (source / "db_backups").mkdir(exist_ok=True)
    (source / "db_backups/history.txt").write_text("keep original history", encoding="utf-8")
    expected = projects(source_db)
    before = hashes(source)
    target = root / "fuul-native-workspace"
    bridge = program / ("desktop_read_bridge" + SUFFIX)
    gui = program / ("fuul" + SUFFIX)

    # Refuse an unresolved SQLite sidecar before creating any workspace.
    wal = source / "projects.sqlite3-wal"
    wal.write_bytes(b"fixture unresolved journal")
    run([bridge, "--import-workspace", source, target], env, ok=False)
    assert not target.exists() and wal.read_bytes() == b"fixture unresolved journal"
    wal.unlink()
    assert hashes(source) == before

    # Refuse a pending restore, even though its containing history directory
    # would otherwise be excluded from a legacy copy.
    pending = source / "db_backups/restore_pending.json"
    pending.write_text("{}", encoding="utf-8")
    run([bridge, "--import-workspace", source, target], env, ok=False)
    assert not target.exists()
    pending.unlink()

    # Real Qt account switching, filtering, and pin/unpin/repin via the same
    # no-argument workspace startup path; only the folder picker is scripted.
    run([gui, "--workspace-reference-test", root], env, timeout=180)
    assert (target / ".fuul-workspace-ready").is_file()
    assert (target / "gemini/projects/project_1/project_glossary.json").read_bytes() == glossary.read_bytes()
    assert not (target / "db_backups/history.txt").exists()
    assert hashes(source) == before
    for row in expected:
        if row["rulate_book_id"] == 900001:
            row["is_pinned"] = 1
    assert projects(target / "projects.sqlite3") == expected

    # Reopen the same copy without reimporting, confirm actual GUI state,
    # and refuse a second import into the already existing workspace.
    run([gui, "--workspace-reference-test", root], env, timeout=180)
    assert projects(target / "projects.sqlite3") == expected
    run([bridge, "--import-workspace", source, target], env, ok=False)
    assert projects(target / "projects.sqlite3") == expected
    assert hashes(source) == before
    # Use the same startup entry and actual modal registration forms.
    marker = root / "registry-test"
    marker.touch()
    run([gui, "--workspace-reference-test", root], env, timeout=180)
    marker.unlink()
    with closing(sqlite3.connect(target / "projects.sqlite3")) as db:
        account = db.execute(
            "SELECT id,site_user_id,auth_status FROM rulate_accounts WHERE login='reference-new'"
        ).fetchone()
        assert account is not None and account[1:] == (900000003, "new")
        assert db.execute("SELECT COUNT(*) FROM rulate_accounts").fetchone() == (3,)
        assert db.execute(
            "SELECT account_id,title_ru,rulate_chapter_count FROM projects WHERE rulate_book_id=900005"
        ).fetchone() == (account[0], "Новый проект", 12)
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    registered = projects(target / "projects.sqlite3")
    assert len(registered) == 5
    assert [row for row in registered if row["rulate_book_id"] != 900005] == expected
    (root / "registry-reopen").touch()
    run([gui, "--workspace-reference-test", root], env, timeout=180)
    assert projects(target / "projects.sqlite3") == registered
    assert hashes(source) == before
    (root / "registry-reopen").unlink()
    exercise_source_import(program, root, env, target, registered)
    exercise_workspace_keys(program, root, env, target)
    exercise_glossary_exchange(program, root, env, target)
    exercise_glossary_generation(program, root, env, target)
    from workspace_publication_probe import exercise_publication
    exercise_publication(program, root, env, target)
    assert hashes(source) == before
    print("PASS local account and project creation, duplicate refusal, restart and unchanged original")
    print("PASS local preview import, real Qt write, restart and unchanged original")



def epub_fixture(path):
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("mimetype", "application/epub+zip")
        archive.writestr("META-INF/container.xml", """
<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">
<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>""")
        archive.writestr("OEBPS/content.opf", """
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">
<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:identifier id="id">fixture</dc:identifier><dc:title>Fixture</dc:title><dc:language>en</dc:language></metadata>
<manifest><item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/><item id="c2" href="c2.xhtml" media-type="application/xhtml+xml"/></manifest>
<spine><itemref idref="c1"/><itemref idref="c2"/></spine></package>""")
        for i in (1, 2):
            archive.writestr(f"OEBPS/c{i}.xhtml", f"""
<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Chapter {i}</title></head>
<body><h1>Chapter {i}</h1><p>EPUB original text for chapter {i}. This is a substantive original chapter containing enough words for inspection.</p></body></html>""")


def exercise_source_import(program, root, env, target, registered):
    txt = root / "fixture-original.txt"
    epub = root / "fixture-original.epub"
    txt.write_text("Chapter 1\n原文一。 First original.\n\nChapter 2\n原文二。 Second original.\n",
                   encoding="utf-8")
    epub_fixture(epub)
    originals = {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in (txt, epub)}
    gui = program / ("fuul" + SUFFIX)
    marker = root / "source-test"
    marker.touch()
    run([gui, "--workspace-reference-test", root], env, timeout=300)
    marker.unlink()
    with closing(sqlite3.connect(target / "projects.sqlite3")) as db:
        project = db.execute("SELECT id FROM projects WHERE rulate_book_id=900005").fetchone()[0]
        sources = db.execute(
            "SELECT id,source_book_id,source_url,toc_count,auto_check FROM project_sources "
            "WHERE project_id=? ORDER BY id", (project,)
        ).fetchall()
        assert len(sources) == 2 and all(row[1] > 0 and row[3:] == (2, 0) for row in sources)
        for i, row in enumerate(sources):
            chapters = db.execute(
                "SELECT chapter_index,chapter_title,source_text,parse_status,translated_text "
                "FROM source_chapters WHERE project_source_id=? ORDER BY chapter_index", (row[0],)
            ).fetchall()
            assert [chapter[0] for chapter in chapters] == [1, 2]
            assert all(chapter[3:] == ("saved", "") for chapter in chapters)
            assert all(f"Chapter {n}" in chapter[1] for n, chapter in enumerate(chapters, 1))
            if i == 0:
                assert chapters[0][2].strip() == "原文一。 First original."
                assert chapters[1][2].strip() == "原文二。 Second original."
            else:
                assert all("EPUB original text" in chapter[2] for chapter in chapters)
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    with closing(sqlite3.connect(target / "source_parser/china_projects.db")) as db:
        assert db.execute("SELECT COUNT(*) FROM books").fetchone() == (2,)
        assert db.execute("SELECT COUNT(*) FROM book_toc_entries").fetchone() == (4,)
    current = projects(target / "projects.sqlite3")
    assert [row for row in current if row["rulate_book_id"] != 900005] == [
        row for row in registered if row["rulate_book_id"] != 900005]
    # Prove the same source archive via the actual bridge before exercising Qt.
    # A failure here reports the OS/backend error instead of hiding it in a GUI exit code.
    bridge = program / ("desktop_read_bridge" + SUFFIX)
    with closing(sqlite3.connect(target / "projects.sqlite3")) as conn:
        account = conn.execute("SELECT account_id FROM projects WHERE id=?", (project,)).fetchone()[0]
    direct = root / "fixture-source-direct.zip"
    command = [bridge, "--workspace-chapter-exchange", target, account, project,
               sources[0][0], "source", direct, "2027-01-01T00:00:00", "-", "EXPORT_EXCHANGE"]
    result = run(command, env)
    assert json.loads(result.stdout)["status"] == "EXPORTED" and direct.is_file()
    direct_bytes = direct.read_bytes()
    run(command, env, ok=False)
    assert direct.read_bytes() == direct_bytes
    with zipfile.ZipFile(direct) as archive:
        assert archive.testzip() is None
        assert archive.read("original/000001.txt").decode().strip() == "原文一。 First original."
        assert archive.read("chapters/000002.txt").decode().strip() == "原文二。 Second original."
        assert not any(info.flag_bits & 1 for info in archive.infolist())
    (root / "source-reopen").touch()
    try:
        run([gui, "--workspace-reference-test", root], env, timeout=180)
    finally:
        (root / "source-reopen").unlink()
    assert projects(target / "projects.sqlite3") == current
    assert {path: hashlib.sha256(path.read_bytes()).hexdigest() for path in originals} == originals
    with zipfile.ZipFile(root / "fixture-source-export.zip") as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["kind"] == "source" and manifest["chapter_count"] == 2
        assert archive.read("original/000001.txt").decode().strip() == "原文一。 First original."
        assert archive.read("chapters/000002.txt").decode().strip() == "原文二。 Second original."
        assert not any(info.flag_bits & 1 for info in archive.infolist())
    exercise_chapter_exchange(program, root, env, target, project, sources[1][0])
    print("PASS TXT/EPUB preview, confirmed local import, catalog and chapter readback, restart")




def exercise_chapter_exchange(program, root, env, target, project, source):
    bridge = program / ("desktop_read_bridge" + SUFFIX)
    database = target / "projects.sqlite3"
    with closing(sqlite3.connect(database)) as conn, conn:
        account = conn.execute("SELECT account_id FROM projects WHERE id=?", (project,)).fetchone()[0]
        conn.execute("UPDATE source_chapters SET translated_text='Fixture translation',"
                     "translated_html='<p>Fixture translation</p>',translated_text_len=19,"
                     "translation_status='edited' WHERE project_source_id=? AND chapter_index=1", (source,))
        original = conn.execute("SELECT source_text FROM source_chapters WHERE project_source_id=? "
                                "AND chapter_index=1", (source,)).fetchone()[0]
    def invoke(action, path, consent, expected="", ok=True, owner=account, sid=source):
        result = run([bridge, "--workspace-chapter-exchange", target, owner, project, sid,
                      action, path, "2027-01-01T00:00:00", expected, consent], env, ok=ok, timeout=180)
        return json.loads(result.stdout) if ok else None
    archive = root / "translation-exchange.zip"
    assert invoke("translation", archive, "EXPORT_EXCHANGE")["status"] == "EXPORTED"
    archive_bytes = archive.read_bytes()
    invoke("translation", archive, "EXPORT_EXCHANGE", ok=False)
    assert archive.read_bytes() == archive_bytes
    invoke("source", target / "refused.zip", "EXPORT_EXCHANGE", ok=False)
    invoke("source", root / "foreign.zip", "EXPORT_EXCHANGE", ok=False, owner=account+100000)
    assert not (target / "refused.zip").exists() and not (root / "foreign.zip").exists()
    docx = root / "translation-exchange.docx"
    assert invoke("translation", docx, "EXPORT_EXCHANGE")["status"] == "EXPORTED"
    assert invoke("preview", docx, "READ_EXCHANGE")["chapter_count"] == 1
    edited = root / "translation-edited.zip"
    with zipfile.ZipFile(archive) as inp, zipfile.ZipFile(edited, "w", zipfile.ZIP_DEFLATED) as out:
        for name in inp.namelist():
            out.writestr(name, "Revised translation".encode() if name == "chapters/000001.txt" else inp.read(name))
    preview = invoke("preview", edited, "READ_EXCHANGE")
    assert preview["same_source"] and preview["chapter_count"] == preview["existing"] == 1
    invoke("import", edited, "IMPORT_SAME_SOURCE", "0"*64, ok=False)
    invoke("import", edited, "IMPORT_SAME_SOURCE", preview["fingerprint"], ok=False, sid=source+100000)
    assert invoke("import", edited, "IMPORT_SAME_SOURCE", preview["fingerprint"])["status"] == "IMPORTED"
    invoke("import", edited, "IMPORT_SAME_SOURCE", preview["fingerprint"], ok=False)
    with closing(sqlite3.connect(database)) as conn:
        assert conn.execute("SELECT source_text,translated_text,translation_status FROM source_chapters "
                            "WHERE project_source_id=? AND chapter_index=1", (source,)).fetchone() == (
                                original,"Revised translation","edited")
        assert conn.execute("SELECT COUNT(*) FROM source_chapters WHERE project_source_id=?", (source,)).fetchone()==(2,)
        assert conn.execute("PRAGMA integrity_check").fetchone()==("ok",)
    assert archive.read_bytes() == archive_bytes
    ready = root / "ready-translation.txt"
    ready.write_text("Глава 1\nНовая редакция первой главы.\n\nГлава 2\nГотовый перевод второй главы.\n", encoding="utf-8")
    draft = invoke("ready-preview", ready, "READ_READY_SKIP")
    assert [row["action"] for row in draft["chapters"]] == ["conflict", "import"], draft
    assert draft["will_import"] == 1
    invoke("ready-import", ready, "IMPORT_READY_REPLACE", draft["fingerprint"], ok=False)
    assert invoke("ready-import", ready, "IMPORT_READY_SKIP", draft["fingerprint"])["result"]["imported"] == 1
    with closing(sqlite3.connect(database)) as conn, conn:
        conn.execute("UPDATE source_chapters SET publish_error='RULATE_CREATE_UNCERTAIN: fixture' "
                     "WHERE project_source_id=? AND chapter_index=2", (source,))
    ready.write_text("Глава 1\nУточнённая первая глава.\n\nГлава 2\nНе заменять вторую главу.\n", encoding="utf-8")
    draft = invoke("ready-preview", ready, "READ_READY_REPLACE")
    assert [row["action"] for row in draft["chapters"]] == ["replace", "protected"], draft
    assert invoke("ready-import", ready, "IMPORT_READY_REPLACE", draft["fingerprint"])["result"]["imported"] == 1
    with closing(sqlite3.connect(database)) as conn, conn:
        rows = conn.execute("SELECT translated_text,publish_error FROM source_chapters "
                            "WHERE project_source_id=? ORDER BY chapter_index", (source,)).fetchall()
        assert rows[0][0] == "Уточнённая первая глава."
        assert rows[1] == ("Готовый перевод второй главы.", "RULATE_CREATE_UNCERTAIN: fixture")
        # Clear only the synthetic test fault; never release a real uncertain receipt.
        conn.execute("UPDATE source_chapters SET publish_error='' WHERE project_source_id=? AND chapter_index=2",(source,))
    print("PASS ready TXT import, reviewed replacement, unresolved Rulate receipt preservation")
    print("PASS ordinary GUI source ZIP export, translation ZIP/DOCX, reviewed reimport, stale/foreign/no-clobber guards")


def exercise_workspace_keys(program, root, env, target):
    gui = program / ("fuul" + SUFFIX)
    marker = root / "keys-test"
    settings = target / "gemini/settings.json"
    ledger = target / "gemini/rpd_ledger.sqlite3"
    before = projects(target / "projects.sqlite3")
    first = "AIza" + "d" * 35
    second = "AIza" + "e" * 35
    assert not ledger.exists()
    marker.touch()
    result = run([gui, "--workspace-reference-test", root], env, timeout=240)
    marker.unlink()
    data = json.loads(settings.read_text(encoding="utf-8"))
    assert [row["key"] for row in data["api_keys_with_status"]] == [first, second]
    assert all(row["auth_status"]["state"] == "unverified" for row in data["api_keys_with_status"])
    assert data["custom_prompt"] == "preserve fixture" and data["other_setting"] == 42
    entry = ("historical-fixture", hashlib.sha256(first.encode()).hexdigest(),
             "gemini", "gemini-2.5-flash", 100.0)
    with closing(sqlite3.connect(ledger)) as db, db:
        assert db.execute("SELECT COUNT(*) FROM request_ledger").fetchone() == (0,)
        db.execute("INSERT INTO request_ledger VALUES(?,?,?,?,?)", entry)
    (root / "keys-reopen").touch()
    try:
        reopened = run([gui, "--workspace-reference-test", root], env, timeout=240)
    finally:
        (root / "keys-reopen").unlink()
    data = json.loads(settings.read_text(encoding="utf-8"))
    assert [row["key"] for row in data["api_keys_with_status"]] == [second]
    assert data["custom_prompt"] == "preserve fixture" and data["other_setting"] == 42
    with closing(sqlite3.connect(ledger)) as db:
        assert db.execute("SELECT * FROM request_ledger").fetchall() == [entry]
    assert projects(target / "projects.sqlite3") == before
    for secret in (first, second):
        assert secret.encode() not in result.stdout + result.stderr + reopened.stdout + reopened.stderr
    print("PASS local Gemini key creation, duplicate refusal, restart, removal and preserved RPD history")



def exercise_glossary_exchange(program, root, env, target):
    # Seed one existing term with metadata and a generation map. The actual
    # additions and edits must be made through the ordinary Qt card.
    gui = program / ("fuul" + SUFFIX)
    database = target / "projects.sqlite3"
    with closing(sqlite3.connect(database)) as db, db:
        pid = db.execute("SELECT id FROM projects WHERE rulate_book_id=900005").fetchone()[0]
        db.execute("INSERT INTO project_glossary(project_id,original,rus,note) VALUES(?,?,?,?)",
                   (pid, "林月", "Линь Юэ", "персонаж"))
    folder = target / "gemini/projects" / f"project_{pid}"
    folder.mkdir(parents=True, exist_ok=True)
    glossary = folder / "project_glossary.json"
    initial = {"original": "林月", "rus": "Линь Юэ", "note": "персонаж",
               "timestamp": 1000.0, "custom": "keep"}
    glossary.write_text(json.dumps([initial], ensure_ascii=False), encoding="utf-8")
    generation = folder / "glossary_generation_map.json"
    generation.write_text('["chapter_0001.xhtml"]', encoding="utf-8")
    before_generation = generation.read_bytes()
    versions = folder / "glossary_versions.json"
    versions.write_text("{}", encoding="utf-8")
    before_versions = versions.read_bytes()
    incoming = root / "terms.json"
    incoming.write_text(json.dumps({
        "林月": {"rus": "Не заменять при дополнении", "note": "other"},
        "青城": {"translation": "Цинчэн", "note": "город"}
    }, ensure_ascii=False), encoding="utf-8")
    incoming_hash = hashlib.sha256(incoming.read_bytes()).hexdigest()
    (root / "terms.txt").write_text(
        "林月\tЛинь Юэ (уточн.)\tперсонаж\n剑\tмеч\tоружие\n", encoding="utf-8")
    (root / "duplicate-terms.json").write_text(json.dumps([
        {"original": "青城", "rus": "A"}, {"original": "青城", "rus": "B"}
    ], ensure_ascii=False), encoding="utf-8")
    before_projects = projects(database)
    marker = root / "glossary-exchange-test"
    marker.touch()
    run([gui, "--workspace-reference-test", root], env, timeout=240)
    marker.unlink()
    rows = json.loads(glossary.read_text(encoding="utf-8"))
    by_term = {row["original"]: row for row in rows}
    assert len(rows) == len(by_term) == 3
    assert by_term["林月"] == {**initial, "rus": "Линь Юэ (уточн.)"}
    assert by_term["青城"]["rus"] == "Цинчэн" and by_term["剑"]["rus"] == "меч"
    expected = {(row["original"], row["rus"], row["note"]) for row in rows}
    with closing(sqlite3.connect(database)) as db:
        assert set(db.execute("SELECT original,rus,note FROM project_glossary WHERE project_id=?",
                              (pid,))) == expected
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    exported = json.loads((root / "export-terms.json").read_text(encoding="utf-8"))
    assert {(row["original"], row["rus"], row["note"]) for row in exported} == expected
    assert {tuple(line.split("\t")) for line in
            (root / "export-terms.txt").read_text(encoding="utf-8").splitlines()} == expected
    assert hashlib.sha256(incoming.read_bytes()).hexdigest() == incoming_hash
    assert generation.read_bytes() == before_generation and versions.read_bytes() == before_versions
    assert not (target / ".fuul_glossary_txn.json").exists()
    assert projects(database) == before_projects
    before_bytes = glossary.read_bytes()
    (root / "glossary-exchange-reopen").touch()
    try:
        run([gui, "--workspace-reference-test", root], env, timeout=180)
    finally:
        (root / "glossary-exchange-reopen").unlink()
    assert glossary.read_bytes() == before_bytes
    assert projects(database) == before_projects
    print("PASS ordinary glossary import supplement/merge, cancel/duplicate refusal, JSON/TXT export, restart, original history preserved")



def exercise_glossary_generation(program, root, env, target):
    """Ordinary UI: choose original chapters and key, review, stop, reopen.

    Never acknowledge a provider send. The Rust worker must produce the
    first boundary and persist the same zero-send discovery queue twice.
    """
    gui = program / ("fuul" + SUFFIX)
    worker = program / ("fuul_translate_batch" + SUFFIX)
    database = target / "projects.sqlite3"
    settings = target / "gemini/settings.json"
    ledger = target / "gemini/rpd_ledger.sqlite3"
    with closing(sqlite3.connect(database)) as db:
        pid, account = db.execute(
            "SELECT id,account_id FROM projects WHERE rulate_book_id=900005").fetchone()
        source = db.execute(
            "SELECT id FROM project_sources WHERE project_id=? AND source_url LIKE '%fixture-original.txt'",
            (pid,)).fetchone()[0]
        before_chapters = db.execute("SELECT * FROM source_chapters ORDER BY id").fetchall()
        before_terms = db.execute("SELECT * FROM project_glossary ORDER BY id").fetchall()
    folder = target / "gemini/projects" / f"project_{pid}"
    before_glossary = hashes(folder)
    before_settings = settings.read_bytes()
    with closing(sqlite3.connect(ledger)) as db:
        before_ledger = db.execute("SELECT * FROM request_ledger ORDER BY request_id").fetchall()
    before_projects = projects(database)
    marker = root / "glossary-generation-test"
    marker.touch()
    run([gui, "--workspace-reference-test", root], env, timeout=240)
    jobs = list(target.glob(".fuul-glossary-*"))
    assert len(jobs) == 1 and jobs[0].is_dir()
    job = jobs[0]
    assert set(p.name for p in job.iterdir()) == {
        "identity.json", "source.epub", "queue-0.sqlite", "step-0.json"}
    before_job = hashes(job)
    with closing(sqlite3.connect(job / "queue-0.sqlite")) as db:
        assert db.execute("SELECT status FROM tasks").fetchall() == [("pending",)]
        assert db.execute("SELECT COUNT(*) FROM glossary_results").fetchone() == (3,)
    run([gui, "--workspace-reference-test", root], env, timeout=240)
    marker.unlink()
    assert hashes(job) == before_job

    # An altered approval and an unresolved start are rejected before the
    # provider is constructed. Keep the synthetic input and old queue intact.
    scope = [str(target), str(account), str(pid), str(source)]
    selection = {"chapters": [1, 2], "model_id": "gemini-2.5-flash",
                 "key_sha256": hashlib.sha256(("AIza" + "e" * 35).encode()).hexdigest(),
                 "max_requests": 3}

    def invoke(mode, body, ok=True):
        result = subprocess.run([str(worker), mode, *scope], env=env,
                                input=(json.dumps(body) + "\n").encode(),
                                capture_output=True, timeout=120)
        assert (result.returncode == 0) == ok, (mode, result.returncode, result.stderr)
        return json.loads(result.stdout) if ok else None

    draft = invoke("--disposable-glossary-draft", selection)
    assert draft["state"] == {"status": "RESUME", "settled": 0}
    approved = {"consent": "GENERATE_GLOSSARY_WITH_CONFIRMED_REQUESTS", "plan": draft["plan"]}
    changed = json.loads(json.dumps(approved))
    changed["plan"]["identity"]["chapters"][0]["revision"] = "0" * 64
    invoke("--disposable-glossary-events", changed, ok=False)
    inflight = job / "inflight.json"
    inflight.write_text('{"step":1,"task":"discovery"}', encoding="utf-8")
    held = invoke("--disposable-glossary-draft", selection)
    assert held["state"]["status"] == "HOLD"
    invoke("--disposable-glossary-events", approved, ok=False)
    inflight.unlink()  # synthetic fault fixture only, not a recovery action
    assert hashes(job) == before_job
    assert settings.read_bytes() == before_settings and hashes(folder) == before_glossary
    assert projects(database) == before_projects
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("SELECT * FROM source_chapters ORDER BY id").fetchall() == before_chapters
        assert db.execute("SELECT * FROM project_glossary ORDER BY id").fetchall() == before_terms
    with closing(sqlite3.connect(ledger)) as db:
        assert db.execute("SELECT * FROM request_ledger ORDER BY request_id").fetchall() == before_ledger
    print("PASS ordinary glossary AI review, zero-send pause/reopen, stale approval and inflight HOLD")


def exercise_workspace_batch(program, root, env):
    # Reuse the same Python-schema fixture and real live-batch UI oracle.
    # The source contains only synthetic keys. Never permit the first send.
    from check_db_translation import seed
    from check_translation_events import rows
    from qt_batch_probe import provider_fixture
    import json

    source = root / "fuul-native-source"
    source.mkdir()
    _, before, _ = seed(source)
    (source / ".fuul-test-profile").unlink()  # synthetic source, never user data
    keys, _, _, provider_before = provider_fixture(source)
    source_before = hashes(source)
    target = root / "fuul-native-workspace"
    (root / "batch-test").touch()
    result = run([program / ("fuul" + SUFFIX), "--workspace-reference-test", root],
                 env, timeout=300)
    receipt = root / "evidence/batch/result.txt"
    assert "PASS native live batch approval and cancellation before send" in receipt.read_text(encoding="utf-8")
    assert (target / ".fuul-workspace-ready").is_file()
    raw = (target / ".fuul-translation-live-batch.json").read_bytes()
    manifest = json.loads(raw)
    assert manifest["consent"] == "SEND_SELECTED_BATCH_TO_GEMINI_ONCE"
    assert [chapter["chapter_index"] for chapter in manifest["chapters"]] == [1, 2]
    assert manifest["model_id"] == "gemini-2.5-flash" and manifest["workers"] == 2
    assert rows(target) == before
    assert [(target / "gemini" / name).read_bytes()
            for name in ("settings.json", "rpd_ledger.sqlite3")] == provider_before
    assert not list(target.glob(".fuul-live-*.json")) and not list(target.glob(".fuul-batch-*"))
    assert not any(key.encode() in raw + result.stdout + result.stderr for key in keys)
    assert hashes(source) == source_before
    print("PASS ordinary workspace Gemini controls, explicit approval, zero sends, unchanged source")


def exercise_public_source_admission(program, root, env, target):
    """Synthetic direct binding, cancel before any HTTPS request."""
    db = target / "projects.sqlite3"
    bridge = program / ("desktop_read_bridge" + SUFFIX)
    catalog = target / "source_parser/china_projects.db"
    url = "https://101kks.com/book/123.html"
    with closing(sqlite3.connect(catalog)) as conn, conn:
        book = conn.execute("INSERT INTO books(cn_title,chapter_count,notes) VALUES(?,2,'monitor fixture')",
                            ("Monitor fixture",)).lastrowid
        conn.execute("INSERT INTO book_sources(book_id,domain,book_url,external_book_id,chapter_count,"
                     "is_primary,last_scan_status) VALUES(?,'101kks.com',?,'123',2,1,'ok')",(book,url))
        for index in (1,2):
            conn.execute("INSERT INTO book_toc_entries(book_id,source_url,chapter_index,chapter_title,chapter_url) "
                         "VALUES(?,?,?,?,?)",(book,url,index,f"Chapter {index}",f"https://101kks.com/txt/123/{index}.html"))
    with closing(sqlite3.connect(db)) as conn, conn:
        project, owner = conn.execute("SELECT id,account_id FROM projects WHERE rulate_book_id=900005").fetchone()
        source = conn.execute(
            "INSERT INTO project_sources(project_id,source_book_id,source_url,domain,external_book_id,toc_count,"
            "auto_check,next_check_at) VALUES(?,?,?,?,?,?,1,'2026-08-25T00:00:00Z')",
            (project,book,url,"101kks.com","123",2)
        ).lastrowid
    # Global opt-in stays disabled; the two actual native card sessions only
    # toggle the existing source flag, proving that disabling survives restart.
    gui = program / ("fuul" + SUFFIX)
    for name, expected in (("monitor-flag-test",(0,"2026-08-25T00:00:00Z")),
                           ("monitor-flag-reopen",(1,""))):
        marker = root / name
        marker.touch()
        try:
            result = run([gui,"--workspace-reference-test",root],env,timeout=180)
            print(result.stdout.decode("utf-8", errors="replace"), end="")
        except Exception:
            with closing(sqlite3.connect(db)) as conn:
                print("Monitor flag SQLite after failed GUI:", conn.execute(
                    "SELECT auto_check,next_check_at FROM project_sources WHERE id=?", (source,)).fetchone())
            raise
        finally:
            marker.unlink()
        with closing(sqlite3.connect(db)) as conn:
            assert conn.execute("SELECT auto_check,next_check_at FROM project_sources WHERE id=?",
                                (source,)).fetchone()==expected
            assert conn.execute("SELECT COUNT(*) FROM source_chapters WHERE project_source_id=?",
                                (source,)).fetchone()==(0,)
    settings=json.loads((target/".fuul-source-monitor-ui.json").read_text(encoding="utf-8"))
    assert settings["enabled"] is False
    print("PASS Qt monitor flag off/on across restart, local-only settings and preserved schedule")
    scope=[str(target),str(owner),str(project),str(source)]
    def invoke(mode, request, ok=True, owner_scope=scope):
        result=subprocess.run([str(bridge),mode,*owner_scope],env=env,
            input=(json.dumps(request)+"\ncancel\n").encode(),capture_output=True,timeout=120)
        assert (result.returncode==0)==ok,(mode,result.stderr)
        return [json.loads(line) for line in result.stdout.splitlines()] if ok else []
    # The monitor reads the exact local catalog, not the sparse collected chapter rows.
    monitor={"consent":"REVIEW_LOCAL_SOURCE_MONITOR","now":1787529600,"interval_hours":6}
    reviewed=invoke("--workspace-source-monitor",monitor)[0]
    assert reviewed["remote_requests"]==0 and reviewed["source"]["source_book_id"]==book
    assert [row["index"] for row in reviewed["toc"]]==[1,2]
    probe={**monitor,"consent":"PROBE_APPROVED_SOURCE_MONITOR","expected":reviewed["fingerprint"]}
    events=invoke("--workspace-source-monitor",probe)
    assert events[0]=={"event":"source_monitor_probe","done":0,"total":1}
    assert events[-1]=={"status":"CANCELLED","remote_requests":0,"persisted":False}
    invoke("--workspace-source-monitor",{**probe,"expected":"0"*64},False)
    save={**probe,"consent":"CHECK_AND_SAVE_APPROVED_SOURCE_MONITOR"}
    assert invoke("--workspace-source-monitor",save)[-1]=={"status":"CANCELLED","remote_requests":0,"persisted":False}
    assert invoke("--workspace-source-monitor",monitor)[0]==reviewed
    invoke("--workspace-source-monitor",monitor,False,[scope[0],str(owner+100000),*scope[2:]])
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE project_sources SET auto_check=0 WHERE id=?",(source,))
    invoke("--workspace-source-monitor",monitor,False)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE project_sources SET auto_check=1,next_check_at='2026-08-25T00:00:00Z' WHERE id=?",(source,))
    invoke("--workspace-source-monitor",monitor,False)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE project_sources SET next_check_at='' WHERE id=?",(source,))
    with closing(sqlite3.connect(catalog)) as conn, conn:
        conn.execute("UPDATE book_toc_entries SET chapter_title='Changed' WHERE book_id=? AND chapter_index=1",(book,))
    invoke("--workspace-source-monitor",probe,False)
    with closing(sqlite3.connect(catalog)) as conn, conn:
        conn.execute("UPDATE book_toc_entries SET chapter_title='Chapter 1' WHERE book_id=? AND chapter_index=1",(book,))
    assert invoke("--workspace-source-monitor",monitor)[0]==reviewed
    tick={"consent":"RUN_ENABLED_SOURCE_MONITOR_TICK","now":1787529600,"interval_hours":6,"after":source-1}
    def tick_call(request, ok=True):
        result=subprocess.run([str(bridge),"--workspace-source-monitor-tick",str(target)],env=env,
            input=(json.dumps(request)+"\ncancel\n").encode(),capture_output=True,timeout=120)
        assert (result.returncode==0)==ok,(request,result.stderr)
        return [json.loads(line) for line in result.stdout.splitlines()] if ok else []
    events=tick_call(tick)
    assert events[0]=={"event":"source_monitor_selected","cursor":source}
    assert events[1]=={"event":"source_monitor_probe","done":0,"total":1}
    assert events[-1]=={"status":"CANCELLED","remote_requests":0,"persisted":False}
    tick_call({**tick,"consent":"wrong"},False)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE project_sources SET auto_check=0 WHERE id=?",(source,))
    events=tick_call(tick)
    assert len(events)==1 and events[0]["status"]=="IDLE" and events[0]["remote_requests"]==0
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE project_sources SET auto_check=1 WHERE id=?",(source,))
    assert invoke("--workspace-source-monitor",monitor)[0]==reviewed
    print("PASS scheduler tick selects one exact due source, disabled refusal, cancellation before HTTPS")
    print("PASS read-only source monitor: exact catalog, stale/foreign/disabled/not-due refusal, cancellation before HTTPS")

    # Cancel before creating the HTTP client. Negative admission never fetches.
    payload={"consent":"COLLECT_APPROVED_PUBLIC_SOURCE","expected":"0"*64,"indexes":[1,2]}
    events=invoke("--workspace-source-collect",payload)
    assert events[0]=={"event":"source_collection","done":0,"total":2}
    assert events[-1]["status"]=="CANCELLED" and events[-1]["worker_closed"]
    invoke("--workspace-source-collect",{**payload,"indexes":[1,1]},False)
    invoke("--workspace-source-collect",{**payload,"consent":"wrong"},False)
    invoke("--workspace-source-collect",payload,False,[scope[0],str(owner+100000),*scope[2:]])
    invoke("--workspace-source-review",{"consent":"wrong"},False)
    with closing(sqlite3.connect(db)) as conn, conn:
        assert conn.execute("SELECT COUNT(*) FROM source_chapters WHERE project_source_id=?",(source,)).fetchone()==(0,)
        assert conn.execute("SELECT toc_count FROM project_sources WHERE id=?",(source,)).fetchone()==(2,)
        conn.execute("UPDATE project_sources SET toc_count=0 WHERE id=?",(source,))
    # The same collector is now reachable from a saved exact queue, including
    # a new source with no cached TOC. All CI requests cancel before network.
    def local(request, ok=True, account=owner):
        result=subprocess.run([str(bridge),"--workspace-auto",str(target),str(account)],env=env,
            input=(json.dumps(request)+"\n").encode(),capture_output=True,timeout=120)
        assert (result.returncode==0)==ok,(request.get("action"),result.stderr)
        return json.loads(result.stdout) if ok else None
    status=local({"action":"status"})
    assert status["active"] is None
    assert any(row["source"]==source and row["toc_count"]==0 for row in status["catalog"])
    selection={"account":owner,"books":[{"project":project,"source":source,
        "first":1,"last":2,"paid":True,"delayed":False,"delay_seconds":0.5,
        "ads":{"free":False,"paid":False}}]}
    review=local({"action":"preview","selection":selection})
    assert review["books"][0]["phase"]=="source_scan"
    assert review["books"][0]["missing_source"]==[1,2]
    saved=local({"action":"save","selection":selection,"expected":review["fingerprint"],
                 "consent":"SAVE_NATIVE_AUTO_QUEUE_ONLY"})
    run_id=saved["run"]
    binding={"run":run_id,"expected":review["fingerprint"]}
    queued={**payload,"queue":binding}
    invoke("--workspace-auto-source-collect",payload,False)
    invoke("--workspace-source-collect",queued,False)
    invoke("--workspace-auto-source-collect",{**queued,"indexes":[2]},False)
    invoke("--workspace-auto-source-collect",{**queued,"indexes":[1,2,3]},False)
    invoke("--workspace-auto-source-collect",{**queued,"queue":{**binding,"expected":"0"*64}},False)
    invoke("--workspace-auto-source-review",{"consent":"READ_PUBLIC_SOURCE_CATALOG",
        "queue":{**binding,"run":run_id+1}},False)
    invoke("--workspace-auto-source-collect",queued,False,[scope[0],str(owner+100000),*scope[2:]])
    before=local({"action":"history","run":run_id})
    events=invoke("--workspace-auto-source-collect",queued)
    assert events[0]=={"event":"source_collection","done":0,"total":2}
    assert events[-1]["status"]=="CANCELLED" and events[-1]["worker_closed"]
    assert local({"action":"history","run":run_id})==before
    assert local({"action":"status"})["active"]["review"]["fingerprint"]==review["fingerprint"]
    assert local({"action":"cancel","run":run_id,"consent":"CANCEL_NATIVE_AUTO_QUEUE_ONLY"})["status"]=="CANCELLED"
    with closing(sqlite3.connect(db)) as conn, conn:
        assert conn.execute("SELECT COUNT(*) FROM source_chapters WHERE project_source_id=?",(source,)).fetchone()==(0,)
        assert conn.execute("SELECT toc_count FROM project_sources WHERE id=?",(source,)).fetchone()==(0,)
        conn.execute("DELETE FROM project_sources WHERE id=?",(source,))
    with closing(sqlite3.connect(catalog)) as conn, conn:
        conn.execute("DELETE FROM book_toc_entries WHERE book_id=?",(book,))
        conn.execute("DELETE FROM book_sources WHERE book_id=?",(book,))
        conn.execute("DELETE FROM books WHERE id=?",(book,))
    print("PASS queue-bound public-source admission: exact first unfinished range, stale/foreign/gap refusal, zero requests")
    print("PASS ordinary public-source admission, duplicate and foreign-scope rejection, pre-network cancellation")


def exercise_legacy_journals(program, root, env):
    """Use real SQLite crash fixtures, not a fabricated journal-only success."""
    base = root / "legacy-journals"
    base.mkdir()
    source = base / "fuul-native-source"
    source.mkdir()
    database = source / "projects.sqlite3"
    bridge = program / ("desktop_read_bridge" + SUFFIX)
    target = base / "fuul-native-workspace"
    run([sys.executable, ROOT / "tools/migration/desktop/seed_gui_fixture.py", database],
        {**env, "FULL_CYCLE_DATA_DIR": str(source)})
    # A terminated process leaves committed changes only in the WAL.
    script = """
import os, sqlite3, sys
c = sqlite3.connect(sys.argv[1])
c.execute('PRAGMA journal_mode=WAL')
c.execute('PRAGMA wal_autocheckpoint=0')
c.execute('CREATE TABLE IF NOT EXISTS import_journal_probe(value TEXT)')
c.execute('DELETE FROM import_journal_probe')
c.execute("INSERT INTO import_journal_probe VALUES('committed')")
c.commit()
c.execute("INSERT INTO import_journal_probe VALUES('uncommitted')")
os._exit(0)
"""
    run([sys.executable, "-c", script, database], env)
    # Cover a nested database outside the fixed backup allowlist, as used
    # by browser profiles and queues.
    extra = source / "nested"
    extra.mkdir()
    nested = extra / "cache.db"
    run([sys.executable, "-c", script, nested], env)
    for db in (database, nested):
        assert Path(str(db) + "-wal").stat().st_size > 32
    # SQLite PERSIST leaves an inactive rollback journal after commit.
    persistent = extra / "persistent.db"
    with closing(sqlite3.connect(persistent)) as db:
        assert db.execute("PRAGMA journal_mode=PERSIST").fetchone()[0] == "persist"
        db.execute("CREATE TABLE probe(value TEXT)")
        db.execute("INSERT INTO probe VALUES('persisted')")
        db.commit()
    assert Path(str(persistent) + "-journal").is_file()
    # Real standalone hot rollback journal, with pages forced to disk
    # before the process dies. SQLite must roll back uncommitted changes.
    rollback = extra / "rollback.db"
    rollback_script = """
import os, sqlite3, sys
c = sqlite3.connect(sys.argv[1])
c.execute('PRAGMA journal_mode=DELETE')
c.execute('PRAGMA synchronous=FULL')
c.execute('PRAGMA cache_size=10')
c.execute('CREATE TABLE probe(id INTEGER PRIMARY KEY, value BLOB)')
c.executemany("INSERT INTO probe VALUES(?, ?)", ((i, b'A'*3000) for i in range(120)))
c.commit()
c.execute("UPDATE probe SET value=?", (b'B'*3000,))
os._exit(0)
"""
    run([sys.executable, "-c", rollback_script, rollback], env)
    rollback_journal = Path(str(rollback) + "-journal")
    assert rollback_journal.stat().st_size > 28
    assert rollback_journal.read_bytes()[:8] == bytes.fromhex("d9d505f920a163d7")
    before = hashes(source)
    run([bridge, "--import-workspace", source, target], env, timeout=180)
    assert hashes(source) == before
    for db in (target / "projects.sqlite3", target / "nested/cache.db"):
        with closing(sqlite3.connect(db)) as conn:
            assert conn.execute("SELECT value FROM import_journal_probe").fetchall() == [("committed",)]
            assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            assert conn.execute("PRAGMA journal_mode").fetchone() == ("delete",)
    with closing(sqlite3.connect(target / "nested/persistent.db")) as conn:
        assert conn.execute("SELECT value FROM probe").fetchall() == [("persisted",)]
    with closing(sqlite3.connect(target / "nested/rollback.db")) as conn:
        assert conn.execute("SELECT COUNT(*) FROM probe WHERE value=?", (b"A"*3000,)).fetchone() == (120,)
        assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    assert not any(p.name.endswith(("-wal", "-shm", "-journal")) for p in target.rglob("*"))
    assert hashes(source) == before
    shutil.rmtree(target)
    # Reject damaged real WAL headers/frames, and report the owning DB.
    wal = Path(str(database) + "-wal")
    original = wal.read_bytes()
    for offset in (24, 32 + 24):
        damaged = bytearray(original)
        damaged[offset] ^= 0x80
        wal.write_bytes(damaged)
        corrupt = hashes(source)
        result = run([bridge, "--import-workspace", source, target], env, ok=False)
        assert b"projects.sqlite3" in result.stderr and not target.exists()
        assert hashes(source) == corrupt
    wal.write_bytes(original)
    orphan = source / "orphan.db-wal"
    orphan.write_bytes(b"orphan")
    before_orphan = hashes(source)
    result = run([bridge, "--import-workspace", source, target], env, ok=False)
    assert b"orphan.db-wal" in result.stderr and not target.exists()
    assert hashes(source) == before_orphan
    orphan.unlink()
    assert hashes(source) == before
    print("PASS legacy SQLite journal recovery: committed WAL, rollback, nested DBs, unchanged originals, damaged/orphan refusal")


def exercise_live_workspace(program, root, env):
    base = root / "live-workspace"
    base.mkdir()
    (base / "live-workspace-test").touch()
    legacy = base / "legacy"
    legacy.mkdir()
    seed = legacy / "fuul-native-seed"
    seed.mkdir()
    run([sys.executable, ROOT / "tools/migration/desktop/seed_gui_fixture.py",
         seed / "projects.sqlite3"], {**env, "FULL_CYCLE_DATA_DIR": str(seed)})
    data = legacy / "data"
    seed.rename(data)
    db = data / "projects.sqlite3"
    bridge = program / ("desktop_read_bridge" + SUFFIX)
    gui = program / ("fuul" + SUFFIX)
    command = [bridge, "--attach-live-workspace", data, "OPEN_EXISTING_PROFILE"]
    # The user-reported profile predates pinning and several other additive
    # changes. Simulate an actual old schema, not a fully migrated fixture.
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("ALTER TABLE projects DROP COLUMN is_pinned")
        conn.execute("ALTER TABLE projects DROP COLUMN translation_prompt_name")
        conn.execute("ALTER TABLE projects DROP COLUMN translation_prompt_text")
        conn.execute("ALTER TABLE source_chapters DROP COLUMN edited_source_text")
        conn.execute("DROP TABLE project_runtime_summary")
        conn.execute("DROP INDEX idx_projects_account")
        conn.execute("DROP TABLE book_funnel_choices")
        conn.execute("CREATE TABLE retained_user_data(id INTEGER PRIMARY KEY, text TEXT)")
        conn.execute("INSERT INTO retained_user_data VALUES(7,'keep')")
        conn.execute("UPDATE projects SET title_ru=title_ru WHERE rulate_book_id=900001")
        conn.commit()
    # Preserve real committed WAL records on the existing database.
    crash = """
import os, sqlite3, sys
c = sqlite3.connect(sys.argv[1])
c.execute('PRAGMA journal_mode=WAL')
c.execute('PRAGMA wal_autocheckpoint=0')
c.execute('CREATE TABLE live_probe(value TEXT)')
c.execute("INSERT INTO live_probe VALUES('committed')")
c.commit()
c.execute("INSERT INTO live_probe VALUES('uncommitted')")
os._exit(0)
"""
    run([sys.executable, "-c", crash, db], env)
    assert Path(str(db) + "-wal").stat().st_size > 32
    canary = data / "library-canary.bin"
    with canary.open("wb") as stream:
        stream.write(b"existing library")
        stream.truncate(8*1024*1024)
    canary_hash = hashlib.sha256(canary.read_bytes()).hexdigest()
    pending = legacy / ".legacy_import_pending.json"
    pending.write_text("{}", encoding="utf-8")
    run(command, env, ok=False)
    assert not (data / ".fuul-live-profile").exists()
    pending.unlink()
    # Real Qt startup uses the existing path, and actual UI pin operations
    # are committed to that same database rather than a copied workspace.
    run([gui, "--workspace-reference-test", base], env, timeout=180)
    assert (data / ".fuul-live-profile").read_bytes() == b"FUUL live profile v1\n"
    assert Path((base / "live-profile-path.txt").read_text(encoding="utf-8").strip()).resolve()==data.resolve()
    assert not (base / "fuul-native-workspace").exists()
    assert not any((data / name).exists() for name in (
        ".fuul-test-profile", ".fuul-managed-profile", ".fuul-workspace-ready"))
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT value FROM live_probe").fetchall()==[("committed",)]
        assert conn.execute("SELECT is_pinned FROM projects WHERE rulate_book_id=900001").fetchone()==(1,)
        assert conn.execute("PRAGMA integrity_check").fetchone()==("ok",)
    assert not list((data / "db_backups").glob("db_m08_*.zip"))
    backups = list((data / "db_backups").glob("db_schema_projects.sqlite3_*.sqlite3"))
    assert len(backups)==1
    with closing(sqlite3.connect(backups[0])) as conn:
        assert "is_pinned" not in {row[1] for row in conn.execute("PRAGMA table_info(projects)")}
        assert conn.execute("SELECT value FROM live_probe").fetchall()==[("committed",)]
        assert conn.execute("SELECT text FROM retained_user_data WHERE id=7").fetchone()==("keep",)
        assert conn.execute("PRAGMA integrity_check").fetchone()==("ok",)
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT text FROM retained_user_data WHERE id=7").fetchone()==("keep",)
        assert conn.execute("SELECT COUNT(*) FROM project_runtime_summary WHERE summary_version=2").fetchone()==(4,)
        assert conn.execute("SELECT COUNT(*) FROM book_funnel_choices").fetchone()==(0,)
        assert conn.execute("SELECT COUNT(*) FROM sqlite_schema WHERE name='idx_projects_account'").fetchone()==(1,)
    assert hashlib.sha256(canary.read_bytes()).hexdigest()==canary_hash
    print("PASS old Python project schema upgraded in place with one verified database-only backup")
    before_health = hashlib.sha256(db.read_bytes()).hexdigest()
    run([gui, "--portable-health-check", db], env, timeout=100)
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before_health
    assert hashlib.sha256(canary.read_bytes()).hexdigest() == canary_hash
    assert list((data / "db_backups").glob("db_schema_projects.sqlite3_*.sqlite3")) == backups
    print("PASS portable candidate launches real read-only Qt against existing profile")
    # Opening again remembers the path, and another native session cannot
    # acquire the owner lease until the first reader has exited.
    run([gui, "--workspace-reference-test", base], env, timeout=180)
    assert list((data / "db_backups").glob("db_schema_projects.sqlite3_*.sqlite3"))==backups
    run([bridge, db, "--fixture-write"], env, ok=False)
    run([bridge, db, "--managed-disposable-profile"], env, ok=False)
    process = subprocess.Popen([str(bridge), str(db), "--managed-live-profile"],
        env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        process.stdin.write(b'{"op":"accounts","epoch":0,"today":"2026-01-01"}\n')
        process.stdin.flush()
        reply = json.loads(process.stdout.readline())
        assert reply["ok"] and reply["value"]["fixture_writable"]
        run([bridge, db, "--managed-live-profile"], env, ok=False, timeout=15)
        run(command, env, ok=False, timeout=15)
    finally:
        process.stdin.close()
        if process.wait(timeout=30)!=0:
            raise AssertionError(process.stderr.read())
    run(command, env)
    incompatible = base / "incompatible"
    incompatible.mkdir()
    with closing(sqlite3.connect(incompatible / "projects.sqlite3")) as conn:
        conn.execute("CREATE TABLE unrelated(n INTEGER)")
    run([gui, "--portable-health-check", incompatible / "projects.sqlite3"], env, ok=False, timeout=15)
    run([bridge, "--attach-live-workspace", incompatible, "OPEN_EXISTING_PROFILE"], env, ok=False)
    assert not (incompatible / ".fuul-live-profile").exists()
    assert not (base / "fuul-native-workspace").exists()
    assert not list(base.rglob("fuul-write-stage-*"))
    assert not list((data / "db_backups").glob("db_m08_*.zip"))
    print("PASS existing user profile: real Qt write in place, WAL recovery, remembered path, no copy, native owner exclusion")


def exercise_legacy_discovery(gui, root, env):
    discovery = root / "legacy-discovery"
    discovery.mkdir()
    (discovery / "legacy-discovery-test").touch()
    for relative in (
        "LocalAppData/FullCycleApp/data", "home/.full_cycle_app/data",
        "explicit/data", "legacy/data", "portable/data",
        "unrelated/old-release/data", "managed/data",
    ):
        folder = discovery / relative
        folder.mkdir(parents=True)
        # Discovery checks the location and marker only; the Rust importer
        # validates actual SQLite on a separate copy before admission.
        (folder / "projects.sqlite3").write_bytes(b"discovery fixture")
    (discovery / "portable/portable.flag").touch()
    (discovery / "managed/data/.fuul-workspace-ready").touch()
    before = hashes(discovery)
    result = run([gui, "--workspace-reference-test", discovery], env, timeout=30)
    assert hashes(discovery) == before
    assert not (discovery / "fuul-native-workspace").exists()
    print((result.stdout + result.stderr).decode("utf-8", errors="replace"), end="")
    print("PASS automatic legacy discovery leaves all source bytes unchanged")


def main():
    gui, bridge, batch, publication, evidence, output = (Path(arg).resolve() for arg in sys.argv[1:])
    evidence.mkdir(parents=True, exist_ok=False)
    with tempfile.TemporaryDirectory(prefix="fuul-preview-") as directory:
        root = Path(directory).resolve()
        home = root / "home"
        home.mkdir()
        env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home),
               "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}
        if os.name != "nt":
            env["QT_QPA_PLATFORM"] = "offscreen"
        program = root / "FUUL-preview"
        stage(gui, bridge, batch, publication, program, env)
        exercise_legacy_discovery(program / ("fuul" + SUFFIX), root, env)
        exercise_legacy_journals(program, root, env)
        exercise_live_workspace(program, root, env)
        exercise(program, root, env)
        from workspace_erolate_probe import exercise_erolate
        target = root / "fuul-native-workspace"
        failures = []
        import traceback
        try:
            exercise_erolate(program / ("desktop_read_bridge" + SUFFIX), env, target,
                             program / ("fuul_publication_lab" + SUFFIX))
            marker = root / "erolate-ui-test"
            marker.touch()
            try:
                result = run([program / ("fuul" + SUFFIX), "--workspace-reference-test", root], env, timeout=180)
                print(result.stdout.decode("utf-8", errors="replace"), end="")
            finally:
                marker.unlink()
            with closing(sqlite3.connect(target / "erolate.sqlite3")) as db:
                assert db.execute("SELECT COUNT(*) FROM erolate_books b JOIN erolate_links l ON l.id=b.link_id "
                                  "WHERE l.erolate_user_id=559 AND b.book_id=4000 AND b.excluded=0").fetchone()==(1,)
                assert db.execute("SELECT COUNT(*) FROM erolate_matches WHERE origin='auto'").fetchone()==(1,)
                assert db.execute("SELECT COUNT(*) FROM erolate_ad_log WHERE status='review'").fetchone()==(1,)
        except Exception:
            traceback.print_exc()
            failures.append("Erolate")
        try:
            exercise_public_source_admission(program, root, env, target)
        except Exception:
            traceback.print_exc()
            failures.append("source monitoring")
        if failures:
            raise AssertionError("Native workspace acceptance failed: " + ", ".join(failures))
        batch_root = root / "batch-preview"
        batch_root.mkdir()
        exercise_workspace_batch(program, batch_root, env)
        shutil.copytree(root / "evidence/initial", evidence / "initial")
        shutil.copytree(batch_root / "evidence/batch", evidence / "batch")
        (evidence / "result.txt").write_text(
            "PASS local preview import, real Qt write, restart and unchanged original\n",
            encoding="utf-8",
        )
        output.mkdir(parents=True, exist_ok=False)
        if os.name == "nt":
            shutil.make_archive(str(output / "FUUL-local-preview-windows"), "zip",
                                root_dir=root, base_dir=program.name)
        else:
            with tarfile.open(output / "FUUL-local-preview-linux.tar.gz", "w:gz") as archive:
                archive.add(program, arcname=program.name)


if __name__ == "__main__":
    main()
