"""Original-schema recorded publication lab. Synthetic receipts never leave temp profile."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

from check_publication_review import seed


def snapshot(db,source,project):
    with closing(sqlite3.connect(db)) as conn:
        conn.row_factory=sqlite3.Row
        return ([dict(row) for row in conn.execute(
            "SELECT chapter_index,source_text,edited_source_text,normalized_source_text,"
            "translated_text,translated_html,publish_status,rulate_chapter_id FROM source_chapters "
            "WHERE project_source_id=? ORDER BY chapter_index",(source,))],
            [dict(row) for row in conn.execute(
            "SELECT id,project_id,account_id,body_text,scheduled_at,access_mode,subscription_level_id,"
            "status,remote_url,confirmation_method FROM boosty_posts WHERE project_id=? ORDER BY id",(project,))])


def invoke(lab,root,owner,project,mode,body=None,ok=True):
    command=[str(lab),mode,str(root),str(owner),str(project)]
    raw="" if body is None else json.dumps(body,ensure_ascii=False)+"\n"
    result=subprocess.run(command,input=raw,encoding="utf-8",capture_output=True,timeout=60)
    assert (result.returncode==0)==ok,(mode,result.stdout,result.stderr)
    return json.loads(result.stdout.splitlines()[-1]) if ok else result.stderr


def check_stale_toc(lab, root, owner, project, source, approved):
    # The independent recorded remote begins empty; a stale local count must
    # block the exact same queue used by the live browser worker.
    db = root / "projects.sqlite3"
    with closing(sqlite3.connect(db)) as conn, conn:
        assert conn.execute("SELECT COUNT(*) FROM rulate_chapters WHERE project_id=?",
                            (project,)).fetchone() == (0,)
        conn.execute("UPDATE projects SET rulate_chapter_count=17 WHERE id=?", (project,))
    before = snapshot(db, source, project)
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        proc = subprocess.Popen([str(lab), "--events", str(root), str(owner), str(project)],
                                stdin=subprocess.PIPE, stdout=stdout, stderr=stderr)
        try:
            proc.stdin.write((json.dumps(approved)+"\ncontinue\n").encode())
            proc.stdin.flush()
            # Keep stdin open until the worker exits. EOF is cancellation.
            assert proc.wait(timeout=90) == 0
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)
            proc.stdin.close()
        stdout.seek(0)
        stderr.seek(0)
        events = [json.loads(line) for line in stdout.read().splitlines()]
        assert events[0] == {"event":"publish","done":0,"total":2}
        terminal = events[-1]
        assert terminal["transport"] == "recorded" and terminal["remote_requests"] == 0
        assert terminal["saved"] == 0 and terminal["status"] == "SETTLED", (events,stderr.read())
        assert terminal["result"]["status"] == "REVIEW_REQUIRED"
        assert terminal["result"]["fixture_progress"] == []
        assert terminal["result"]["fixture_toc_reads"] == 2
    assert snapshot(db, source, project) == before
    with closing(sqlite3.connect(db)) as conn, conn:
        assert conn.execute("SELECT rulate_chapter_count FROM projects WHERE id=?",
                            (project,)).fetchone() == (17,)
        assert conn.execute("SELECT COUNT(*) FROM rulate_chapters WHERE project_id=?",
                            (project,)).fetchone() == (0,)
        # Initialize the success fixture consistently with the empty remote.
        conn.execute("UPDATE projects SET rulate_chapter_count=0 WHERE id=?", (project,))
    print("PASS shared Rulate batch rejects divergent TOC before publication")


def check_managed_owner(bridge,root,owner,project):
    """Actual bridge protocol: exclusive owner, no held idle writer, orderly EOF."""
    db=root/"projects.sqlite3"
    marker=root/".fuul-managed-profile"
    base=[str(bridge),str(db)]
    command=base+["--managed-disposable-profile"]

    def reject():
        result=subprocess.run(command,input="",text=True,capture_output=True,timeout=60)
        assert result.returncode!=0 and not result.stdout,(result.stdout,result.stderr)

    def start(args):
        return subprocess.Popen(args,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                                text=True,encoding="utf-8")

    def exchange(proc,op,**kwargs):
        proc.stdin.write(json.dumps({"op":op,"epoch":1,"today":"2027-01-01",**kwargs})+"\n")
        proc.stdin.flush()
        line=proc.stdout.readline()
        assert line,"bridge did not return a JSONL reply"
        result=json.loads(line)
        assert result["op"]==op
        return result

    def close(proc):
        proc.stdin.close()
        proc.wait(timeout=60)
        assert proc.returncode==0,proc.stderr.read()

    reject()  # managed authority requires a separate existing marker
    marker.write_bytes(b"managed-disposable\n")
    busy=start(base+["--fixture-write"])
    try:
        assert exchange(busy,"accounts")["value"]["fixture_writable"]
        reject()  # cannot admit a managed profile while its writer is held
    finally:
        close(busy)
    managed=start(command)
    try:
        assert exchange(managed,"accounts")["value"]["fixture_writable"]
        backups=set((root/"db_backups").glob("*.zip"))
        reject()  # second managed instance must fail before another backup
        assert set((root/"db_backups").glob("*.zip"))==backups
        reply=exchange(managed,"choose",account=owner)
        for _ in range(300):
            if not reply["busy"]:
                break
            import time
            time.sleep(0.02)
            reply=exchange(managed,"poll")
        assert not reply["busy"] and reply["ok"]
        state={"account":owner,"id":project,"source":0,"expected":"active","state":"completed"}
        # The managed reader holds its owner lease, not the writer lease.
        # A separate cooperative worker can acquire the common writer.
        worker=start(base+["--fixture-write"])
        try:
            assert exchange(worker,"accounts")["value"]["fixture_writable"]
            assert not exchange(managed,"project_lifecycle",**state)["ok"]
        finally:
            close(worker)
        assert exchange(managed,"project_lifecycle",**state)["value"]["saved"]
        with closing(sqlite3.connect(db)) as conn:
            assert conn.execute("SELECT lifecycle_status FROM projects WHERE id=?",(project,)).fetchone()==("completed",)
        assert exchange(managed,"project_lifecycle",**{**state,"expected":"completed","state":"active"})["value"]["saved"]
    finally:
        close(managed)
    reopened=subprocess.run(command,input="",text=True,capture_output=True,timeout=60)
    assert reopened.returncode==0,reopened.stderr
    print("PASS managed profile owner: duplicate and busy rejection, released writer, scoped local commits, reopen")


def main():
    gui,bridge,lab,output=(Path(arg).resolve() for arg in sys.argv[1:])
    output.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="fuul-native-publication-lab-") as directory:
        root=Path(directory).resolve()
        db=root/"projects.sqlite3"
        env={**os.environ,"FULL_CYCLE_DATA_DIR":str(root),"PYTHONUTF8":"1"}
        if os.name!="nt":
            env["QT_QPA_PLATFORM"]="offscreen"
        subprocess.run([sys.executable,str(Path(__file__).with_name("seed_gui_fixture.py")),str(db)],
                       env=env,check=True,timeout=60)
        project,owner,source,creator,level,posts=seed(db)
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("UPDATE projects SET cover_url='/i/book/90/0/900002.jpg' WHERE rulate_book_id=900002")
            ad_project=conn.execute("SELECT id FROM projects WHERE rulate_book_id=900002 AND account_id=?",(owner,)).fetchone()[0]
        before=snapshot(db,source,project)
        dbhash=hashlib.sha256(db.read_bytes()).hexdigest()
        (root/".fuul-test-profile").write_bytes(b"disposable\n")
        body={"selection":{"site":"rulate","request":{"account":owner,"project":project,"source":source,
            "chapters":[{"index":1,"paid":True,"delayed":False},{"index":3,"paid":True,"delayed":False}],
            "allow_gaps":True,"delay_seconds":0.0,"spread_seconds":0.0}},
            "now":"2027-01-01T00:00:00"}
        review=invoke(lab,root,owner,project,"--review",body)
        assert review["ready"] and len(review["summary"]["items"])==2
        catalog=invoke(lab,root,owner,project,"--catalog")["posts"]
        assert [row["id"] for row in catalog]==posts
        assert all("body_text" not in row and "profile_dir" not in row for row in catalog)
        assert not invoke(lab,root,owner,project+10000,"--catalog")["posts"]
        assert hashlib.sha256(db.read_bytes()).hexdigest()==dbhash
        approved={**body,"expected":review["fingerprint"],"consent":"RUN_RECORDED_PUBLICATION_ONLY"}
        invoke(lab,root,owner,project,"--events",approved,False)
        assert not (root/"db_backups").exists()
        assert snapshot(db,source,project)==before
        (root/".fuul-publication-lab").write_bytes(b"recorded-publication-only\n")
        invoke(lab,root,owner,project,"--events",{**approved,"expected":"0"*64},False)
        assert snapshot(db,source,project)==before
        check_managed_owner(bridge,root,owner,project)
        assert snapshot(db,source,project)==before
        check_stale_toc(lab,root,owner,project,source,approved)
        result=subprocess.run([str(gui),"--backend",str(bridge),"--database",str(db),
            "--managed-disposable-profile","--publication-lab-executor",str(lab),"--publication-reference-test",str(output)],
            env=env,capture_output=True,timeout=300)
        assert result.returncode==0,(result.returncode,result.stdout[-8000:],result.stderr[-8000:])
        evidence=(output/"result.txt").read_text(encoding="utf-8")
        assert "PASS native recorded Rulate and Boosty publication" in evidence
        assert "PASS shared Rulate queue: mixed access, spread pacing, two durable receipts and six TOC observations" in evidence
        assert "PASS managed owner, manual lifecycle between jobs, drained close" in evidence
        assert "PASS advertising on free chapter only, separate verified fragment" in evidence
        reopened=subprocess.run([str(bridge),str(db),"--managed-disposable-profile"],
            input="",text=True,capture_output=True,timeout=60)
        assert reopened.returncode==0,reopened.stderr
        chapters,boosty=snapshot(db,source,project)
        assert [row["publish_status"] for row in chapters]==["published","","published"]
        assert [chapters[i]["rulate_chapter_id"] for i in (0,2)]==[8000000001,8000000003]
        for old,new in zip(before[0],chapters):
            for field in ("source_text","edited_source_text","normalized_source_text","translated_text","translated_html"):
                assert old[field]==new[field],field
        for old,new in zip(before[1],boosty):
            assert new["status"]=="scheduled" and new["confirmation_method"]=="browser"
            assert new["remote_url"].startswith("https://boosty.to/fixture-owner/posts/")
            for field in ("id","project_id","account_id","body_text","scheduled_at","access_mode","subscription_level_id"):
                assert old[field]==new[field],field
        with closing(sqlite3.connect(db)) as conn:
            for index in (1,3):
                assert conn.execute("SELECT rulate_chapter_id,chapter_number,chapter_html,is_paid,is_delayed FROM rulate_chapters "
                    "WHERE project_id=? AND rulate_chapter_id=?",
                    (project,8000000000+index)).fetchall()==[
                        (8000000000+index,index,f"<p>Fixture body {index}</p>",int(index==1),int(index==3))]
            assert conn.execute("SELECT rulate_chapter_count FROM projects WHERE id=?",
                                (project,)).fetchone()==(2,)
            assert conn.execute("SELECT source_chapter_index,rulate_chapter_id FROM source_rulate_links "
                                "WHERE project_id=? AND project_source_id=? ORDER BY source_chapter_index",
                                (project,source)).fetchall()==[(1,8000000001),(3,8000000003)]
            ads=conn.execute("SELECT id,rulate_chapter_id,ad_html,needs_regen,last_action,last_error FROM chapter_ads WHERE owner_project_id=?",(project,)).fetchall()
            assert len(ads)==1 and ads[0][1]==8000000003 and "FULL_CYCLE_PROJECT_ADS_V1" in ads[0][2],ads
            assert ads[0][3:]==(0,"create",""),ads
            assert conn.execute("SELECT advertised_project_id,position FROM chapter_ad_projects WHERE chapter_ad_id=?",(ads[0][0],)).fetchall()==[(ad_project,0)]
            for post in posts:
                events=conn.execute("SELECT event FROM boosty_publish_events WHERE boosty_post_id=? ORDER BY id",(post,)).fetchall()
                assert events[0]==("uploading",) and events[-1]==("scheduled",),events
        assert (root/".fuul-publication-lab").read_bytes()==b"recorded-publication-only\n"
        print("PASS recorded publication: scoped Rulate TOC, Boosty journal, unchanged texts, zero live requests")


if __name__=="__main__":
    main()
