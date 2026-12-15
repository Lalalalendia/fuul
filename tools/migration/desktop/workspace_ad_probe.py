"""Ordinary account-local ad pool and existing chapter admission; no browser launch."""
from contextlib import closing
import json
import sqlite3
import subprocess


def exercise_ads(bridge, root, env, target, owner, project, chapter_index=1):
    db=target/"projects.sqlite3"
    with closing(sqlite3.connect(db)) as conn, conn:
        foreign=conn.execute("SELECT id,account_id FROM projects WHERE rulate_book_id=900002").fetchone()
        # This fixture's newly registered account starts with just one project.
        ad_book=conn.execute("INSERT INTO projects(account_id,rulate_book_id,rulate_url,title_ru,cover_url) "
            "VALUES(?,?,?,?,?)",(owner,970000001,"https://tl.rulate.ru/book/970000001",
            "Fixture ad","/i/book/97/0/1.jpg")).lastrowid
        remote=8800000001
        conn.execute("INSERT INTO rulate_chapters(project_id,toc_order,rulate_chapter_id,chapter_number,"
            "chapter_title,chapter_url,is_paid,is_delayed) VALUES(?,?,?,?,?,?,?,?)",
            (project,chapter_index,remote,chapter_index,f"Глава {chapter_index}",f"https://tl.rulate.ru/book/900005/{remote}",0,0))
    def call(mode,payload,ok=True,account=owner):
        args=[str(bridge),mode,str(target),str(account)]
        if mode!="--rulate-ad-settings":
            args.append(str(project))
        if mode=="--rulate-ads":
            args.append(str(root/"nonexistent-driver"))
        result=subprocess.run(args,env=env,input=(json.dumps(payload)+"\ncancel\n").encode(),
                              capture_output=True,timeout=120)
        assert (result.returncode==0)==ok,(mode,result.stderr)
        return [json.loads(line) for line in result.stdout.splitlines()] if ok else []
    settings=call("--rulate-ad-settings",{"action":"read"})[0]
    assert settings["account"]==owner and {r["id"] for r in settings["projects"]}=={project,ad_book}
    patch={"action":"save","consent":"SAVE_LOCAL_AD_SETTINGS","expected":settings["fingerprint"],
           "patch":{"mode":"all","minimum":0,"projects":[{"id":ad_book,"ad_title":"Reviewed ad"}]}}
    call("--rulate-ad-settings",{**patch,"patch":{"projects":[{"id":foreign[0],"ad_title":"Foreign"}]}},False)
    assert call("--rulate-ad-settings",patch)[0]["status"]=="SAVED"
    call("--rulate-ad-settings",patch,False)
    req={"mode":"selected","ids":[remote],"delay_seconds":1.5}
    review=call("--rulate-ads-review",req)[0]
    assert review["ready"] and review["items"][0]["id"]==remote
    assert review["items"][0]["cards"]==[{"id":ad_book,"title":"Reviewed ad"}]
    approved={"selection":req,"expected":review["fingerprint"],"consent":"APPLY_EXISTING_RULATE_ADS"}
    events=call("--rulate-ads",approved)
    assert events[0]=={"event":"ads","done":0,"total":1}
    assert events[-1]["status"]=="CANCELLED" and events[-1]["worker_closed"]
    call("--rulate-ads",{**approved,"consent":"wrong"},False)
    call("--rulate-ads-review",{**req,"ids":[remote+1]},False)
    call("--rulate-ads-review",req,False,foreign[1])
    with closing(sqlite3.connect(db)) as conn, conn:
        assert conn.execute("SELECT COUNT(*) FROM chapter_ads WHERE owner_project_id=?",(project,)).fetchone()==(0,)
        conn.execute("UPDATE projects SET ad_title='Changed after review' WHERE id=?",(ad_book,))
    call("--rulate-ads",approved,False)
    assert not (root/"fuul-native-rulate-profiles").exists()
    print("PASS local scoped advertising settings, exact reviewed maintenance, stale/foreign refusal, pre-browser cancellation")
