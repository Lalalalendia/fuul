"""Independent Python oracle for the real local bridge advertisement planner."""
from contextlib import closing
import sqlite3
import json
import subprocess

from full_cycle_app.erolate.core import build_migration_notice, notice_hash


def exercise_ad_preview(call, main, sidecar, owner, link, other_link, foreign_link,
                        project, foreign_project, bridge, env, root, publication):
    # Three known late existing chapters are temporary fixture rows. A plan must
    # not mutate them, or any of the legacy Erolate journal rows.
    ids = (8799000001, 8799000002, 8799000003)
    with closing(sqlite3.connect(main)) as db, db:
        original_cover, book = db.execute("SELECT cover_url,rulate_book_id FROM projects WHERE id=?",
                                          (project,)).fetchone()
        # The Python renderer permits arbitrary legacy cover URLs; native
        # rendering intentionally only accepts canonical Rulate book covers.
        # Use a trusted known-format fixture for the byte-for-byte oracle.
        cover = "https://tl.rulate.ru/i/book/1/2/3.jpg"
        db.execute("UPDATE projects SET cover_url=? WHERE id=?", (cover,project))
        last = db.execute("SELECT COALESCE(MAX(toc_order),0) FROM rulate_chapters WHERE project_id=?",
                          (project,)).fetchone()[0]
        for offset, (rid, paid, delayed) in enumerate(zip(ids,(0,1,0),(0,0,1)),1):
            db.execute("INSERT INTO rulate_chapters(project_id,toc_order,rulate_chapter_id,chapter_number,"
                       "chapter_title,chapter_url,is_paid,is_delayed,chapter_html,text_len,sync_status) "
                       "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                       (project,last+offset,rid,last+offset,f"Fixture {rid}",
                        f"https://tl.rulate.ru/book/{book}/{rid}",paid,delayed,"<p>Text</p>",4,"synced"))
    try:
        request = {"action":"ad_preview","link":link,"mode":"last_free","projects":[project]}
        plan = call(request)
        assert plan["status"]=="REVIEWED" and plan["remote_writes"]==0 and plan["pool_size"]==1
        assert plan["skipped"]==[] and len(plan["tasks"])==1
        item = plan["tasks"][0]
        assert item["chapter_id"]==ids[0]
        html, advertised = build_migration_notice({"book_id":2052},
            [{"book_id":2052,"title":"First revised","cover_url":cover or ""}],
            seed_text=item["chapter_url"])
        assert item["html"]==html and item["html_hash"]==notice_hash(html)
        assert item["advertised_book_ids"]==advertised==[2052]
        assert call(request)==plan
        # The real native executor must reject stale or foreign scope and
        # honor cancellation before any browser is started or journaled.
        def admit(payload, ok=True, account=owner, target=project, operation="apply"):
            result = subprocess.run(
                [str(bridge),f"--workspace-erolate-ad-{operation}",str(root),str(account),
                 str(target),str(root/"must-not-launch-driver")],env=env,
                input=(json.dumps(payload)+"\ncancel\n").encode(),
                capture_output=True,timeout=60)
            assert (result.returncode==0)==ok,(payload,result.stdout,result.stderr)
            if ok:
                return [json.loads(line) for line in result.stdout.splitlines()]
            assert not result.stdout
        command={"consent":"APPLY_REVIEWED_EROLATE_AD","link":link,"chapter":ids[0],
                 "mode":"last_free","expected":plan["fingerprint"]}
        assert admit(command)==[
            {"event":"erolate_ad_admit","done":0,"total":1},
            {"event":"erolate_ad_finished","status":"CANCELLED","link":link,
             "project":project,"chapter":ids[0],"result":None,"worker_closed":True}]
        admit({**command,"expected":"0"*64},False)
        admit({**command,"chapter":ids[1]},False)
        admit({**command,"link":foreign_link},False)
        admit({**command,"consent":"wrong"},False)
        admit(command,False,target=foreign_project)
        admit({"consent":"RECONCILE_EROLATE_AD_READ_ONLY","link":link,"chapter":ids[0]},
              False,operation="reconcile")
        assert call(request)==plan
        print("PASS Erolate ad executor admission: stale/foreign/wrong chapter refusal and cancel before browser")
        assert call({**request,"mode":"last_all"})["tasks"][0]["chapter_id"]==ids[1]
        full=call({**request,"mode":"all_chapters"})
        all_tasks=full["tasks"]
        assert {item["chapter_id"] for item in all_tasks}.issuperset(ids)
        # Batch admission binds the entire original list and its exact fingerprint.
        def batch(payload, ok=True, account=owner):
            result = subprocess.run(
                [str(bridge),"--workspace-erolate-ad-batch",str(root),str(account),
                 str(root/"must-not-launch-driver")],env=env,
                input=(json.dumps(payload)+"\ncancel\n").encode(),
                capture_output=True,timeout=60)
            assert (result.returncode==0)==ok,(payload,result.stdout,result.stderr)
            if ok:
                return [json.loads(line) for line in result.stdout.splitlines()]
            assert not result.stdout
        command={"consent":"APPLY_REVIEWED_EROLATE_AD_BATCH","link":link,
                 "mode":"all_chapters","projects":[project],"expected":full["fingerprint"]}
        assert batch(command)==[
            {"event":"erolate_ad_batch_admit","done":0,"total":len(all_tasks)},
            {"event":"erolate_ad_batch_finished","link":link,"fingerprint":full["fingerprint"],
             "total":len(all_tasks),"result":{"status":"CANCELLED","saved":0},"worker_closed":True}]
        batch({**command,"expected":"0"*64},False)
        batch({**command,"projects":[project,project]},False)
        batch({**command,"projects":[project,foreign_project]},False)
        batch({**command,"projects":[]},False)
        batch({**command,"link":foreign_link},False)
        batch({**command,"mode":"wrong"},False)
        batch({**command,"consent":"wrong"},False)
        assert call({**request,"mode":"all_chapters"})==full
        # More than 32 existing chapters must survive exact preview and admission.
        large_ids = tuple(range(8799010001, 8799010066))
        with closing(sqlite3.connect(main)) as db, db:
            for offset, rid in enumerate(large_ids, 4):
                db.execute("INSERT INTO rulate_chapters(project_id,toc_order,rulate_chapter_id,chapter_number,"
                           "chapter_title,chapter_url,is_paid,is_delayed,chapter_html,text_len,sync_status) "
                           "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                           (project,last+offset,rid,last+offset,f"Fixture {rid}",
                            f"https://tl.rulate.ru/book/{book}/{rid}",0,0,"<p>Text</p>",4,"synced"))
        try:
            large = call({**request,"mode":"all_chapters"})
            expected_ids = [item["chapter_id"] for item in large["tasks"]]
            assert len(expected_ids)==len(all_tasks)+len(large_ids)
            assert expected_ids[-len(large_ids):]==list(large_ids)
            assert call({**request,"mode":"all_chapters"})==large
            large_command={**command,"expected":large["fingerprint"]}
            assert batch(large_command)==[
                {"event":"erolate_ad_batch_admit","done":0,"total":len(expected_ids)},
                {"event":"erolate_ad_batch_finished","link":link,"fingerprint":large["fingerprint"],
                 "total":len(expected_ids),"result":{"status":"CANCELLED","saved":0},"worker_closed":True}]
            batch(command,False)
            print("PASS Erolate large preview/admission: exact ordered scope beyond 32 chapters")
        finally:
            with closing(sqlite3.connect(main)) as db, db:
                db.executemany("DELETE FROM rulate_chapters WHERE project_id=? AND rulate_chapter_id=?",
                               [(project,rid) for rid in large_ids])
        print("PASS Erolate batch admission: exact original scope, cancellation and stale/foreign/duplicate refusal")
        from workspace_erolate_recorded_probe import exercise_recorded
        exercise_recorded(publication, bridge, env, root, owner, link, project, ids, plan)
        call({**request,"projects":[foreign_project]},False)
        call({**request,"link":foreign_link},False)
        call({**request,"projects":[project,project]},False)
        call({**request,"mode":"wrong"},False)
        with closing(sqlite3.connect(sidecar)) as db, db:
            db.execute("INSERT INTO erolate_ad_log(link_id,project_id,rulate_chapter_id,"
                       "erolate_book_id,html_hash,status) VALUES(?,?,?,?,?,'done')",
                       (link,project,ids[0],2052,item["html_hash"]))
            db.execute("INSERT INTO erolate_ad_log(link_id,project_id,rulate_chapter_id,"
                       "erolate_book_id,html_hash,status) VALUES(?,?,?,?,?,'review')",
                       (other_link,project,ids[1],5001,"uncertain"))
        done=call(request)
        assert done["tasks"]==[] and done["skipped"]==[
            {"project_id":project,"chapter_id":ids[0],"reason":"ALREADY_CURRENT"}]
        uncertain=call({**request,"mode":"last_all"})
        assert uncertain["tasks"]==[] and uncertain["skipped"]==[
            {"project_id":project,"chapter_id":ids[1],"reason":"RECONCILE_REQUIRED"}]
        assert done["fingerprint"]!=plan["fingerprint"]
        with closing(sqlite3.connect(main)) as db:
            assert db.execute("SELECT is_paid,is_delayed,chapter_html FROM rulate_chapters "
                "WHERE project_id=? AND rulate_chapter_id IN (?,?,?) ORDER BY toc_order",
                (project,*ids)).fetchall()==[(0,0,"<p>Text</p>"),(1,0,"<p>Text</p>"),(0,1,"<p>Text</p>")]
        print("PASS Erolate ad preview: exact Python HTML/hash, free/paid/delayed selection, existing receipt and uncertain cross-link refusal")
    finally:
        with closing(sqlite3.connect(sidecar)) as db, db:
            db.execute("DELETE FROM erolate_ad_log WHERE project_id=? AND rulate_chapter_id IN (?,?,?)",
                       (project,*ids))
        with closing(sqlite3.connect(main)) as db, db:
            db.execute("DELETE FROM rulate_chapters WHERE project_id=? AND rulate_chapter_id IN (?,?,?)",
                       (project,*ids))
            db.execute("UPDATE projects SET cover_url=? WHERE id=?", (original_cover,project))
