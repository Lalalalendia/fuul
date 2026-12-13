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
        result=subprocess.run([str(gui),"--backend",str(bridge),"--database",str(db),
            "--publication-lab-executor",str(lab),"--publication-reference-test",str(output)],
            env=env,capture_output=True,timeout=300)
        assert result.returncode==0,(result.returncode,result.stdout[-8000:],result.stderr[-8000:])
        assert "PASS native recorded Rulate and Boosty publication" in (output/"result.txt").read_text(encoding="utf-8")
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
                assert conn.execute("SELECT COUNT(*) FROM rulate_chapters WHERE project_id=? AND rulate_chapter_id=?",
                    (project,8000000000+index)).fetchone()[0]==1
            for post in posts:
                events=conn.execute("SELECT event FROM boosty_publish_events WHERE boosty_post_id=? ORDER BY id",(post,)).fetchall()
                assert events[0]==("uploading",) and events[-1]==("scheduled",),events
        assert (root/".fuul-publication-lab").read_bytes()==b"recorded-publication-only\n"
        print("PASS recorded publication: scoped Rulate TOC, Boosty journal, unchanged texts, zero live requests")


if __name__=="__main__":
    main()
