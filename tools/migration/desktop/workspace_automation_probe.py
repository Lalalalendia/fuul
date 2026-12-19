"""Native queue admission, durable pause and exact receipt review; no live requests."""
from contextlib import closing
import hashlib
import json
import sqlite3
import subprocess


def exercise_automation(bridge, root, env, target, owner, project, source):
    db = target / "projects.sqlite3"

    def local(payload, ok=True, account=owner, error=None):
        result = subprocess.run(
            [str(bridge), "--workspace-auto", str(target), str(account)],
            env=env, input=(json.dumps(payload)+"\n").encode(),
            capture_output=True, timeout=120)
        assert (result.returncode == 0) == ok, (payload, result.stderr)
        if error is not None:
            assert error.encode() in result.stderr, result.stderr
            assert not result.stdout, result.stdout
        return json.loads(result.stdout) if ok else None

    def execute(run, fingerprint, acknowledgment, ok=True, error=None, first_project=project):
        payload = {"run":run,"first_project":first_project,"expected":fingerprint,
            "consent":"RUN_REVIEWED_NATIVE_AUTO_QUEUE","now":"2027-01-01T00:00:00"}
        result = subprocess.run(
            [str(bridge),"--workspace-auto-run",str(target),str(owner),str(root/"no-driver")],
            env=env,input=(json.dumps(payload)+"\n"+acknowledgment+"\n").encode(),
            capture_output=True,timeout=120)
        assert (result.returncode == 0) == ok, result.stderr
        if error is not None:
            assert error.encode() in result.stderr, result.stderr
            assert not result.stdout, result.stdout
        return [json.loads(line) for line in result.stdout.splitlines()] if ok else []

    selection={"account":owner,"books":[{"project":project,"source":source,
        "first":1,"last":2,"paid":True,"delayed":False,"delay_seconds":0.5,
        "ads":{"free":False,"paid":True}}]}
    status=local({"action":"status"})
    assert status["active"] is None
    assert any(row["project"]==project and row["source"]==source for row in status["catalog"])
    review=local({"action":"preview","selection":selection})
    assert review["books"][0]["phase"]=="publish" and review["books"][0]["pending"]==[1,2]
    ads=review["books"][0]["ads"]
    assert ads["options"]=={"free":False,"paid":True} and len(ads["pool_sha256"])==64
    changed_selection={**selection,"books":[{**selection["books"][0],"ads":{"free":False,"paid":False}}]}
    changed_review=local({"action":"preview","selection":changed_selection})
    assert changed_review["fingerprint"]!=review["fingerprint"]
    legacy_selection={**selection,"books":[{key:value for key,value in selection["books"][0].items() if key!="ads"}]}
    legacy_review=local({"action":"preview","selection":legacy_selection})
    assert legacy_review["fingerprint"]==changed_review["fingerprint"]
    approval={"action":"save","selection":selection,"expected":review["fingerprint"],
        "consent":"SAVE_NATIVE_AUTO_QUEUE_ONLY"}
    local({**approval,"expected":"0"*64},False)
    local({**approval,"selection":changed_selection},False)
    local(approval,False,owner+100000)
    retained=target/".fuul-translation-live-batch.json"
    assert not retained.exists()
    retained.write_bytes(b"")
    try:
        blocked=local({"action":"status"})
        assert blocked["active"] is None and blocked["recovery"]["status"]=="BLOCKED"
        local(approval,False,error="invalid retained batch size")
        assert local({"action":"status"})["active"] is None
    finally:
        retained.unlink()
    run=local(approval)["run"]
    assert run>0 and local({"action":"status"})["active"]["id"]==run
    local(approval,False)
    assert local({"action":"status"})["recovery"] is None
    retained=target/".fuul-translation-live-batch.json"
    assert not retained.exists()
    fixture={"consent":"SEND_SELECTED_BATCH_TO_GEMINI_ONCE","account":owner,
        "project":project,"source":source,"workers":1,"model_id":"fixture-only",
        "selected_keys":["a"*64],"request":{},"proxy":{},"custom_prompt":"private-fixture-prompt",
        "chapters":[{"chapter_index":1,"source_hash":"b"*64,"xhtml_sha256":"c"*64,
                     "glossary_sha256":"d"*64}]}
    history_before=local({"action":"history","run":run})
    def retain(value):
        payload=json.dumps(value).encode()
        retained.write_bytes(payload)
        return hashlib.sha256(payload).hexdigest()
    marker=root/"auto-recovery-test"
    try:
        digest=retain(fixture)
        status=local({"action":"status"})
        assert status["recovery"]=={"status":"RECOVERY_REVIEW","account":owner,"project":project,
            "source":source,"sha256":digest,"chapters":[1]}
        assert "private-fixture-prompt" not in json.dumps(status)
        local({"action":"cancel","run":run,"consent":"CANCEL_NATIVE_AUTO_QUEUE_ONLY"},False,
              error="resolve the retained Gemini batch")
        execute(run,review["fingerprint"],"cancel",False,error="resolve the retained Gemini batch")
        assert local({"action":"history","run":run})==history_before
        for mode, payload in [("--workspace-auto-source-review",
                               {"consent":"READ_PUBLIC_SOURCE_CATALOG"}),
                              ("--workspace-auto-source-collect",
                               {"consent":"COLLECT_APPROVED_PUBLIC_SOURCE","expected":"a"*64,"indexes":[1]})]:
            payload["queue"]={"run":run,"expected":review["fingerprint"]}
            refusal=subprocess.run([str(bridge),mode,str(target),str(owner),str(project),str(source)],
                                   env=env,input=(json.dumps(payload)+"\n"+"cancel\n").encode(),
                                   capture_output=True,timeout=120)
            assert refusal.returncode!=0 and not refusal.stdout, refusal.stdout
            assert b"resolve the retained Gemini batch" in refusal.stderr, refusal.stderr
        retain({**fixture,"account":owner+100000})
        assert local({"action":"status"})["recovery"]["status"]=="BLOCKED"
        retain({**fixture,"chapters":[{"chapter_index":3}]})
        assert local({"action":"status"})["recovery"]["status"]=="BLOCKED"
        retain({**fixture,"chapters":[{"chapter_index":1},{"chapter_index":1}]})
        assert local({"action":"status"})["recovery"]["status"]=="BLOCKED"
        digest=retain(fixture)
        marker.touch()
        gui=bridge.with_name("fuul"+bridge.suffix)
        result=subprocess.run([str(gui),"--workspace-reference-test",str(root)],env=env,
                              capture_output=True,timeout=180)
        assert result.returncode==0,(result.returncode,result.stdout,result.stderr)
        assert hashlib.sha256(retained.read_bytes()).hexdigest()==digest
        assert not (target/(".fuul-batch-"+digest)).exists()
        assert local({"action":"history","run":run})==history_before
    finally:
        if marker.exists():
            marker.unlink()
        if retained.exists():
            retained.unlink()
    assert local({"action":"status"})["recovery"] is None
    events=execute(run,review["fingerprint"],"cancel")
    assert events[0]=={"event":"auto_admit","done":0,"total":1}
    assert events[-1]["status"]=="CANCELLED" and events[-1]["published"]==0
    assert events[-1]["worker_closed"]
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE source_chapters SET translation_status='stale' WHERE project_source_id=? AND chapter_index=1",(source,))
    changed=local({"action":"status"})["active"]["review"]
    assert changed["books"][0]["phase"]=="translation" and changed["books"][0]["missing_translation"]==[1]
    preparation={"action":"prepare_translation","run":run,"expected":changed["fingerprint"]}
    history_before=local({"action":"history","run":run})
    retain(fixture)
    try:
        local(preparation,False,error="resolve the retained Gemini batch")
        assert local({"action":"history","run":run})==history_before
    finally:
        retained.unlink()
    projected=local(preparation)
    assert projected["status"]=="PREPARATION_REVIEW" and projected["remote_requests"]==0
    assert (projected["account"],projected["project"],projected["source"])==(owner,project,source)
    assert projected["chapters"]["translation_chapters"]==[] and projected["chapters"]["blocked"]==[1]
    assert [row["chapter_index"] for row in projected["chapters"]["glossary_chapters"]]==[1]
    assert all("source_text" not in row and "translated_text" not in row
               for row in projected["chapters"]["glossary_chapters"])
    assert "rows" in projected["glossary"]
    local({**preparation,"expected":review["fingerprint"]},False)
    local({**preparation,"run":run+1000},False)
    local(preparation,False,owner+100000)
    assert local({"action":"history","run":run})==history_before
    # Fresh untranslated rows are projected, but no provider request/reservation occurs.
    with closing(sqlite3.connect(db)) as conn, conn:
        old=conn.execute("SELECT translated_text,translated_html,translated_text_len,translation_status "
                         "FROM source_chapters WHERE project_source_id=? AND chapter_index=1",(source,)).fetchone()
        conn.execute("UPDATE source_chapters SET translated_text='',translated_html='',translated_text_len=0,"
                     "translation_status='' WHERE project_source_id=? AND chapter_index=1",(source,))
    try:
        fresh_review=local({"action":"status"})["active"]["review"]
        fresh=local({**preparation,"expected":fresh_review["fingerprint"]})
        assert [row["chapter_index"] for row in fresh["chapters"]["translation_chapters"]]==[1]
        assert fresh["chapters"]["blocked"]==[] and fresh["remote_requests"]==0
        # The effective original, not the presence of obsolete raw text, drives readiness.
        with closing(sqlite3.connect(db)) as conn, conn:
            original=conn.execute("SELECT edited_source_text,edited_at FROM source_chapters "
                                  "WHERE project_source_id=? AND chapter_index=1",(source,)).fetchone()
        try:
            def edit(text):
                with closing(sqlite3.connect(db)) as conn, conn:
                    conn.execute("UPDATE source_chapters SET edited_source_text=?,edited_at='fixture' "
                                 "WHERE project_source_id=? AND chapter_index=1",(text,source))
            edit("   ")
            damaged=local({"action":"status"})["active"]["review"]
            assert damaged["books"][0]["phase"]=="review_required"
            assert damaged["books"][0]["needs_review"]==[1]
            assert damaged["books"][0]["missing_source"]==[]
            local({**preparation,"expected":damaged["fingerprint"]},False)
            edit("AAAA")
            first=local({"action":"status"})["active"]["review"]
            first_meta=local({**preparation,"expected":first["fingerprint"]})["chapters"]["translation_chapters"][0]
            edit("BBBB")
            second=local({"action":"status"})["active"]["review"]
            second_meta=local({**preparation,"expected":second["fingerprint"]})["chapters"]["translation_chapters"][0]
            assert first["fingerprint"]!=second["fingerprint"]
            assert first_meta["working_text_len"]==second_meta["working_text_len"]==4
            assert first_meta["working_text_sha256"]!=second_meta["working_text_sha256"]
            local({**preparation,"expected":first["fingerprint"]},False)
            assert local({"action":"history","run":run})==history_before
        finally:
            with closing(sqlite3.connect(db)) as conn, conn:
                conn.execute("UPDATE source_chapters SET edited_source_text=?,edited_at=? "
                             "WHERE project_source_id=? AND chapter_index=1",(*original,source))
    finally:
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("UPDATE source_chapters SET translated_text=?,translated_html=?,translated_text_len=?,"
                         "translation_status=? WHERE project_source_id=? AND chapter_index=1",(*old,source))
    assert local({"action":"status"})["active"]["review"]==changed
    execute(run,review["fingerprint"],"continue",False)
    events=execute(run,changed["fingerprint"],"continue")
    assert events[-1]["status"]=="PAUSED" and events[-1]["stage"]=="translation"
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE source_chapters SET translation_status='edited' WHERE project_source_id=? AND chapter_index=1",(source,))
    history=local({"action":"history","run":run})
    assert history["run"]["status"]=="paused" and any(event["stage"]=="translation" for event in history["events"])
    local({"action":"cancel","run":run,"consent":"CANCEL_NATIVE_AUTO_QUEUE_ONLY"},False,owner+100000)
    assert local({"action":"cancel","run":run,"consent":"CANCEL_NATIVE_AUTO_QUEUE_ONLY"})["status"]=="CANCELLED"
    assert local({"action":"status"})["active"] is None
    assert not (root/"fuul-native-rulate-profiles").exists()
    print("PASS native automation queue: exact selection, stale refusal, durable translation pause, cancellation and scoped history")
    exercise_multi_book(db, local, execute, owner, project, source, selection)
    assert not (root/"fuul-native-rulate-profiles").exists()


def exercise_multi_book(db, local, execute, owner, project, source, selection):
    # A disposable second book has a known TOC but no original chapter rows.
    # An actionable later book must never bypass this first unmet prerequisite.
    remote = 8799900001
    with closing(sqlite3.connect(db)) as conn, conn:
        second = conn.execute(
            "INSERT INTO projects(account_id,rulate_book_id,rulate_url,title_ru) VALUES(?,?,?,?)",
            (owner,remote,f"https://tl.rulate.ru/book/{remote}","Auto queue fixture two")).lastrowid
        second_source = conn.execute(
            "INSERT INTO project_sources(project_id,source_book_id,source_url,domain,external_book_id,toc_count,auto_check) "
            "SELECT ?,source_book_id,source_url,domain,external_book_id,2,0 FROM project_sources WHERE id=?",
            (second,source)).lastrowid
    ready = selection["books"][0]
    blocked = {**ready,"project":second,"source":second_source,"last":1}
    request = {"account":owner,"books":[blocked,ready]}
    run = None
    try:
        preview = local({"action":"preview","selection":request})
        assert [(row["project"],row["phase"]) for row in preview["books"]]==[
            (second,"source_parse"),(project,"publish")]
        assert preview["books"][0]["missing_source"]==[1]
        assert preview["books"][1]["pending"]==[1,2]
        reverse = local({"action":"preview","selection":{**request,"books":[ready,blocked]}})
        assert preview["fingerprint"]!=reverse["fingerprint"]
        local({"action":"preview","selection":{**request,"books":[blocked,blocked]}},False)
        approval = {"action":"save","selection":request,"expected":preview["fingerprint"],
                    "consent":"SAVE_NATIVE_AUTO_QUEUE_ONLY"}
        local({**approval,"expected":reverse["fingerprint"]},False)
        run = local(approval)["run"]
        assert local({"action":"status"})["active"]["review"]==preview
        execute(run,preview["fingerprint"],"continue",False,first_project=project)
        execute(run,reverse["fingerprint"],"continue",False,first_project=second)
        cancelled = execute(run,preview["fingerprint"],"cancel",first_project=second)
        assert cancelled[0]=={"event":"auto_admit","done":0,"total":2}
        assert cancelled[-1]["status"]=="CANCELLED" and cancelled[-1]["published"]==0
        events = execute(run,preview["fingerprint"],"continue",first_project=second)
        assert events==[
            {"event":"auto_admit","done":0,"total":2},
            {"event":"auto_finished","run":run,"fingerprint":preview["fingerprint"],
             "status":"PAUSED","stage":"source_parse","completed":0,"published":0,"worker_closed":True}]
        # A fresh process sees exactly the same order and the blocked checkpoint.
        active = local({"action":"status"})["active"]
        assert active["id"]==run and active["review"]==preview
        assert active["status"]["current_project_id"]==second
        assert active["status"]["current_stage"]=="source_parse"
        history = local({"action":"history","run":run})
        assert any(row["stage"]=="source_parse" and row["project_id"]==second for row in history["events"])
        assert not any(row["project_id"]==project for row in history["events"])
        assert local({"action":"cancel","run":run,"consent":"CANCEL_NATIVE_AUTO_QUEUE_ONLY"})["status"]=="CANCELLED"
        run = None
        assert local({"action":"status"})["active"] is None
        print("PASS native multi-book queue: stable order, stale/reordered scope refusal, first blocked book pauses across restart")
    finally:
        if run is not None:
            local({"action":"cancel","run":run,"consent":"CANCEL_NATIVE_AUTO_QUEUE_ONLY"})
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("DELETE FROM project_sources WHERE id=?",(second_source,))
            conn.execute("DELETE FROM projects WHERE id=?",(second,))
