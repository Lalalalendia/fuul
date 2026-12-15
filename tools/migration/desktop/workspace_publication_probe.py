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
        result = {table: conn.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()
                  for table in ("projects", "source_chapters", "boosty_posts",
                                "boosty_publish_events", "rulate_chapters", "boosty_external_posts")}
        result["boosty_post_chapters"] = conn.execute(
            "SELECT * FROM boosty_post_chapters ORDER BY boosty_post_id,chapter_index").fetchall()
        return result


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
        for index, body in enumerate(bodies, 1):
            conn.execute("UPDATE source_chapters SET translated_html=?,translated_text=?,"
                         "translated_text_len=?,translation_status='edited' "
                         "WHERE project_source_id=? AND chapter_index=?",
                         (f"<h1>Глава {index}</h1><p>{body}</p>", body, len(body), source, index))
    before = snapshot(db)
    scope = [str(target),str(owner),str(project)]

    def invoke(mode, body=None, ok=True, owner_scope=scope):
        raw = b"" if body is None else (json.dumps(body)+"\n").encode()
        result = subprocess.run([str(lab),mode,*owner_scope],env=env,input=raw,
                                capture_output=True,timeout=120)
        assert (result.returncode == 0) == ok, (mode,result.returncode,result.stderr)
        return json.loads(result.stdout) if ok else None

    options = invoke("--boosty-plan-options")
    assert options["next_part"] == 1
    assert options["accounts"] == [{"id":creator,"creator_slug":"preview-fixture"}]
    plan = {"creator":creator,"source":source,"first":1,"last":2,"first_part":1,
            "first_publish_at":"2099-01-02T12:00","interval_days":1,
            "access_mode":"subscribers","level":level,"char_limit":90000,"chapters_per_part":1}
    request = {"selection":plan,"now":"2027-01-01T00:00:00"}
    preview = invoke("--boosty-plan-review",request)
    expected_bodies = [f"Глава {i}\n\n{body}" for i,body in enumerate(bodies,1)]
    assert [(r["part"],r["first"],r["last"],r["scheduled_at"]) for r in preview["items"]] == [
        (1,1,1,"2099-01-02T12:00"),(2,2,2,"2099-01-03T12:00")]
    for item, body in zip(preview["items"], expected_bodies):
        assert item["body_sha256"] == hashlib.sha256(body.encode()).hexdigest()
    approval = {**request,"expected":preview["fingerprint"],"consent":"SAVE_LOCAL_BOOSTY_QUEUE_ONLY"}
    for changes in ({"last":3},{"source":source+100000},{"level":level+100000},
                    {"char_limit":1},{"first_publish_at":"2020-01-01T12:00"},
                    {"access_mode":"once","level":None}):
        invoke("--boosty-plan-review",{**request,"selection":{**plan,**changes}},False)
    invoke("--boosty-plan-review",request,False,[str(target),str(owner+100000),str(project)])
    invoke("--boosty-plan-save",{**approval,"consent":None},False)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE boosty_subscription_levels SET price_text='200' WHERE id=?",(level,))
    invoke("--boosty-plan-save",approval,False)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE boosty_subscription_levels SET price_text='100' WHERE id=?",(level,))
        conn.execute("UPDATE source_chapters SET translation_status='stale' WHERE project_source_id=? AND chapter_index=1",(source,))
    invoke("--boosty-plan-save",approval,False)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE source_chapters SET translation_status='edited' WHERE project_source_id=? AND chapter_index=1",(source,))
        conn.execute("INSERT INTO boosty_external_posts(project_id,creator_slug,title,part_number,"
                     "first_chapter_index,last_chapter_index,remote_url) VALUES(?,?,?,?,?,?,?)",
                     (project,"preview-fixture","Synthetic external",99,2,2,
                      "https://boosty.to/preview-fixture/posts/fixture"))
    invoke("--boosty-plan-review",request,False)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("DELETE FROM boosty_external_posts WHERE project_id=? AND part_number=99",(project,))
    assert snapshot(db) == before
    marker = root / "publication-workspace-test"
    marker.touch()
    result = subprocess.run([str(gui),"--workspace-reference-test",str(root)],env=env,
                            capture_output=True,timeout=240)
    marker.unlink()
    assert result.returncode == 0, (result.returncode,result.stdout,result.stderr)
    rulate = root / "rulate-package.zip"
    boosty = root / "boosty-package.zip"
    check_archive(rulate,"rulate",bodies)
    boosty_review = check_archive(boosty,"boosty",expected_bodies)
    after = snapshot(db)
    for table in ("projects","source_chapters","rulate_chapters","boosty_external_posts"):
        assert after[table] == before[table], table
    with closing(sqlite3.connect(db)) as conn:
        posts = conn.execute("SELECT id,part_number,first_chapter_index,last_chapter_index,body_text,"
            "char_count,scheduled_at,access_mode,subscription_level_id,status,remote_url,confirmation_method "
            "FROM boosty_posts WHERE project_id=? ORDER BY part_number",(project,)).fetchall()
        assert len(posts)==2
        for i, post in enumerate(posts,1):
            body = expected_bodies[i-1]
            assert post[1:] == (i,i,i,body,len(body),f"2099-01-0{i+1}T12:00",
                                "subscribers",level,"ready","","")
            assert conn.execute("SELECT chapter_index,position FROM boosty_post_chapters WHERE boosty_post_id=?",
                                (post[0],)).fetchall() == [(i,1)]
            assert conn.execute("SELECT event FROM boosty_publish_events WHERE boosty_post_id=? ORDER BY id",
                                (post[0],)).fetchall() == [("planned",)]
        assert conn.execute("PRAGMA integrity_check").fetchone()==("ok",)
    assert [row["id"] for row in boosty_review["review"]["summary"]["items"]] == [p[0] for p in posts]
    from workspace_boosty_probe import exercise_boosty
    exercise_boosty(program, root, env, target, owner, project, creator, boosty_review["review"])
    invoke("--boosty-plan-save",approval,False)
    invoke("--boosty-plan-review",{**request,"selection":{**plan,"first_part":20}},False)
    assert invoke("--boosty-plan-options")["next_part"] == 3
    assert snapshot(db)==after
    assert not list(root.glob(".fuul-export-*.partial"))
    assert not (target / ".fuul-publication-lab").exists()
    selection = {"site":"rulate","request":{"account":owner,"project":project,"source":source,
        "chapters":[{"index":i,"paid":True,"delayed":False} for i in (1,2)],
        "allow_gaps":False,"delay_seconds":0.5,"spread_seconds":0.0}}
    request = {"selection":selection,"now":"2027-01-01T00:00:00"}
    review = invoke("--review",request)
    assert review["ready"]
    bridge = program / ("desktop_read_bridge" + suffix)
    from workspace_automation_probe import exercise_automation
    exercise_automation(bridge, root, env, target, owner, project, source)
    single = {**selection, "request": {**selection["request"],
              "chapters": selection["request"]["chapters"][:1]}}
    single_review = invoke("--review", {**request, "selection": single})
    assert single_review["ready"]
    live = {"selection": single["request"], "expected": single_review["fingerprint"],
            "consent": "PUBLISH_RULATE_BATCH", "now": "2027-01-01T00:00:00"}
    def live_cancel(payload, ok=True, owner_id=owner):
        result = subprocess.run([str(bridge), "--rulate-publish", str(target), str(owner_id),
                                 str(project), str(root/"nonexistent-driver")],
                                env=env,input=(json.dumps(payload)+"\ncancel\n").encode(),
                                capture_output=True,timeout=120)
        assert (result.returncode == 0) == ok, (result.returncode,result.stderr)
        if ok:
            events = [json.loads(line) for line in result.stdout.splitlines()]
            assert events[0] == {"event":"publish","done":0,
                                 "total":len(payload["selection"]["chapters"])}
            assert events[-1]["status"] == "CANCELLED" and events[-1]["saved"] == 0
            assert events[-1]["transport"] == "live-rulate"
    live_cancel(live)
    live_cancel({**live,"consent":"wrong"},False)
    live_cancel({**live,"now":"invalid date"},False)
    live_cancel({**live,"expected":"0"*64},False)
    live_cancel({**live,"selection":selection["request"]},False)
    live_cancel({**live,"selection":selection["request"],"expected":review["fingerprint"]})
    mixed = {**selection["request"],"delay_seconds":0.0,"spread_seconds":72.0,
             "chapters":[{"index":1,"paid":True,"delayed":False},
                         {"index":2,"paid":False,"delayed":True}]}
    mixed_review = invoke("--review",{**request,"selection":{"site":"rulate","request":mixed}})
    assert mixed_review["ready"]
    live_cancel({**live,"selection":mixed,"expected":mixed_review["fingerprint"]})
    live_cancel({**live,"selection":{**mixed,"delay_seconds":1.0},"expected":mixed_review["fingerprint"]},False)
    oversized = {**selection["request"],"chapters":[
        {"index":i,"paid":True,"delayed":False} for i in range(1,34)]}
    live_cancel({**live,"selection":oversized},False)
    live_cancel(live,False,owner+100000)
    def sync_cancel(payload, ok=True, owner_id=owner):
        result = subprocess.run([str(bridge), "--rulate-sync-toc", str(target), str(owner_id),
                                 str(project), str(root/"nonexistent-driver")],
                                env=env,input=(json.dumps(payload)+"\ncancel\n").encode(),
                                capture_output=True,timeout=120)
        assert (result.returncode == 0) == ok, (result.returncode,result.stderr)
        if ok:
            events = [json.loads(line) for line in result.stdout.splitlines()]
            assert events[0] == {"event":"sync_toc","done":0,"total":1}
            assert events[-1] == {"event":"sync_finished","status":"CANCELLED","project":project}
    sync_payload = {"consent":"SYNC_RULATE_TOC_ONLY","now":"2027-01-01T00:00:00"}
    sync_cancel(sync_payload)
    sync_cancel({**sync_payload,"consent":"SYNC_RULATE_TEXT_ONLY"})
    sync_cancel({**sync_payload,"consent":"SYNC_RULATE_TEXT_ONLY"},False,owner+100000)
    sync_cancel({**sync_payload,"consent":"wrong"},False)
    sync_cancel({**sync_payload,"now":"invalid"},False)
    sync_cancel(sync_payload,False,owner+100000)
    recovery = {"source":source,"index":1,"remote":999999,"paid":True,"delayed":False}
    payload = {**sync_payload,"consent":"RECOVER_RULATE_ID_ONLY","recovery":recovery}
    sync_cancel(payload,False)  # no uncertain receipt and no remote candidate
    sync_cancel({**sync_payload,"recovery":recovery},False)
    sync_cancel({**sync_payload,"consent":"RECOVER_RULATE_ID_ONLY"},False)
    sync_cancel({**payload,"recovery":{**recovery,"source":source+100000}},False)
    assert snapshot(db) == after
    assert not (root/"fuul-native-rulate-profiles").exists()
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
    # Read-only existing-ID replacement review and explicit cancellation, no real site.
    with closing(sqlite3.connect(db)) as conn, conn:
        for index in (1,2):
            remote=8700000000+index
            conn.execute("INSERT INTO rulate_chapters(project_id,toc_order,rulate_chapter_id,chapter_number,"
                "chapter_title,chapter_url,is_paid,is_delayed,chapter_html,text_len,sync_status) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (project,index,remote,index,f"Глава {index}",f"https://tl.rulate.ru/book/900005/{remote}",
                 1,index-1,f"<p>Old text {index}</p>",20,"synced"))
    file=root/"replacement.txt"
    file.write_text("Глава 101\nНовая первая глава.\n\nГлава 102\nНовая вторая глава.\n",encoding="utf-8")
    replace={"ids":[8700000002,8700000001],"file":str(file),"delay_seconds":0.5}
    def replacement(mode,payload,ok=True,owner_id=owner):
        args=[str(bridge),mode,str(target),str(owner_id),str(project)]
        if mode=="--rulate-reupload":
            args.append(str(root/"nonexistent-driver"))
        result=subprocess.run(args,env=env,input=(json.dumps(payload)+"\ncancel\n").encode(),
                              capture_output=True,timeout=120)
        assert (result.returncode==0)==ok,(mode,result.stderr)
        return [json.loads(line) for line in result.stdout.splitlines()] if ok else []
    before_replace=snapshot(db)
    preview=replacement("--rulate-reupload-review",replace)[0]
    assert preview["ready"] and [row["id"] for row in preview["items"]]==[8700000001,8700000002]
    assert [row["new_title"] for row in preview["items"]]==["Глава 101","Глава 102"]
    approval={"selection":replace,"expected":preview["fingerprint"],"consent":"REUPLOAD_EXISTING_RULATE"}
    events=replacement("--rulate-reupload",approval)
    assert events[0]=={"event":"reupload","done":0,"total":2}
    assert events[-1]["status"]=="CANCELLED" and events[-1]["worker_closed"]
    replacement("--rulate-reupload",{**approval,"consent":"wrong"},False)
    replacement("--rulate-reupload",{**approval,"expected":"0"*64},False)
    replacement("--rulate-reupload-review",{**replace,"ids":[8700000001]},False)
    replacement("--rulate-reupload-review",{**replace,"ids":[8700000001,8700000001]},False)
    replacement("--rulate-reupload-review",replace,False,owner+100000)
    assert snapshot(db)==before_replace
    file.write_text("Глава 101\nИзменённый файл.\n\nГлава 102\nНовая вторая глава.\n",encoding="utf-8")
    replacement("--rulate-reupload",approval,False)
    assert snapshot(db)==before_replace
    assert not list((target/"db_backups").glob("reupload-*.json"))
    assert not (root/"fuul-native-rulate-profiles").exists()
    print("PASS existing-ID replacement review, file order, stale/foreign/duplicate rejection and pre-browser cancellation")
    from workspace_ad_probe import exercise_ads
    exercise_ads(bridge, root, env, target, owner, project, chapter_index=3)
    print("PASS ordinary Rulate/Boosty manual packages: exact text, access/schedule, no overwrite or remote claims")
    print("PASS ordinary Boosty new parts: cancelled preview, exact whole-chapter packing, schedule, append-only queue and duplicate refusal")
