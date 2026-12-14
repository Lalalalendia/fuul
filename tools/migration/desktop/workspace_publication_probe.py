"""Ordinary workspace export: exact bytes, scope and no remote claims."""
from contextlib import closing
import hashlib
import json
import os
import sqlite3
import subprocess
import zipfile


def snapshot(db):
    with closing(sqlite3.connect(db)) as conn:
        return {table: conn.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()
                for table in ("projects", "source_chapters", "boosty_posts",
                              "boosty_publish_events", "rulate_chapters")}


def check_archive(path, site, expected_bodies):
    with zipfile.ZipFile(path) as archive:
        assert archive.testzip() is None
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["purpose"] == "MANUAL_PUBLICATION_ONLY"
        assert manifest["remote_requests"] == 0
        assert manifest["review"]["ready"] and manifest["review"]["summary"]["site"] == site
        documents = manifest["documents"]
        assert len(documents) == len(expected_bodies) == 2
        assert set(archive.namelist()) == {"README.txt", "manifest.json",
                                        *(row["name"] for row in documents)}
        for row, body in zip(documents, expected_bodies):
            data = archive.read(row["name"])
            assert len(data) == row["bytes"]
            assert hashlib.sha256(data).hexdigest() == row["sha256"]
            if site == "boosty":
                assert data.decode("utf-8") == body
            else:
                assert body in data.decode("utf-8")
                assert row["sha256"] == next(item["html_sha256"] for item in
                    manifest["review"]["summary"]["items"] if
                    row["name"] == f"chapter_{item['index']:06}.html")
        return manifest


def exercise_publication(program, root, env, target):
    suffix = ".exe" if os.name == "nt" else ""
    gui = program / ("fuul" + suffix)
    lab = program / ("fuul_publication_lab" + suffix)
    db = target / "projects.sqlite3"
    bodies = ["Переведённое начало", "Переведённое продолжение"]
    with closing(sqlite3.connect(db)) as conn, conn:
        project, owner = conn.execute(
            "SELECT id,account_id FROM projects WHERE rulate_book_id=900005").fetchone()
        source = conn.execute(
            "SELECT id FROM project_sources WHERE project_id=? AND source_url LIKE '%fixture-original.txt'",
            (project,)).fetchone()[0]
        creator = conn.execute("INSERT INTO boosty_accounts(creator_slug) VALUES('preview-fixture')").lastrowid
        level = conn.execute("INSERT INTO boosty_subscription_levels(account_id,name,price_text) "
                             "VALUES(?,'Fixture level','100')", (creator,)).lastrowid
        posts = []
        for index, body in enumerate(bodies, 1):
            conn.execute("UPDATE source_chapters SET translated_html=?,translated_text=?,"
                         "translated_text_len=?,translation_status='edited' "
                         "WHERE project_source_id=? AND chapter_index=?",
                         (f"<h1>Глава {index}</h1><p>{body}</p>", body, len(body), source, index))
            posts.append(conn.execute("INSERT INTO boosty_posts(project_id,account_id,project_source_id,"
                         "part_number,title,first_chapter_index,last_chapter_index,body_text,char_count,"
                         "scheduled_at,access_mode,subscription_level_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                         (project,creator,source,index,f"Fixture({index})",index,index,body,len(body),
                          f"2099-01-0{index+1}T12:00","subscribers",level)).lastrowid)
    before = snapshot(db)
    marker = root / "publication-workspace-test"
    marker.touch()
    result = subprocess.run([str(gui),"--workspace-reference-test",str(root)],env=env,
                            capture_output=True,timeout=240)
    marker.unlink()
    assert result.returncode == 0, (result.returncode,result.stdout,result.stderr)
    rulate = root / "rulate-package.zip"
    boosty = root / "boosty-package.zip"
    check_archive(rulate,"rulate",bodies)
    boosty_review = check_archive(boosty,"boosty",bodies)
    assert [row["id"] for row in boosty_review["review"]["summary"]["items"]] == posts
    assert snapshot(db) == before
    assert not list(root.glob(".fuul-export-*.partial"))
    assert not (target / ".fuul-publication-lab").exists()
    scope = [str(target),str(owner),str(project)]
    selection = {"site":"rulate","request":{"account":owner,"project":project,"source":source,
        "chapters":[{"index":i,"paid":True,"delayed":False} for i in (1,2)],
        "allow_gaps":False,"delay_seconds":0.5,"spread_seconds":0.0}}
    request = {"selection":selection,"now":"2027-01-01T00:00:00"}
    def invoke(mode, body, ok=True, owner_scope=scope):
        result = subprocess.run([str(lab),mode,*owner_scope],env=env,
                                input=(json.dumps(body)+"\n").encode(),capture_output=True,timeout=90)
        assert (result.returncode == 0) == ok, (mode,result.returncode,result.stderr)
        return json.loads(result.stdout) if ok else None
    review = invoke("--review",request)
    assert review["ready"]
    target_path = root / "refused.zip"
    approval = {**request,"expected":review["fingerprint"],"consent":"EXPORT_FOR_MANUAL_PUBLICATION_ONLY",
                "destination":str(target_path)}
    invoke("--workspace-export",{**approval,"consent":None},False)
    invoke("--workspace-export",{**approval,"destination":str(target/"inside.zip")},False)
    invoke("--workspace-export",approval,False,[str(target),str(owner+100000),str(project)])
    assert not target_path.exists() and not (target/"inside.zip").exists()
    original_zip = rulate.read_bytes()
    invoke("--workspace-export",{**approval,"destination":str(rulate)},False)
    assert rulate.read_bytes() == original_zip
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE source_chapters SET translated_html='<p>Changed</p>',translated_text='Changed',"
                     "translated_text_len=7 WHERE project_source_id=? AND chapter_index=1",(source,))
    changed = snapshot(db)
    invoke("--workspace-export",approval,False)
    assert snapshot(db) == changed and not target_path.exists()
    assert not list(root.glob(".fuul-export-*.partial"))
    print("PASS ordinary Rulate/Boosty manual packages: exact text, access/schedule, no overwrite or remote claims")
