"""Original-schema read-only publication review, selection and revision tests."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

from full_cycle_app.storage.store import ProjectStore


def seed(db):
    store = ProjectStore(db)
    try:
        project = store.get_project_by_rulate_id(900001)
        pid, account = int(project["id"]), int(project["account_id"])
        source = store.add_or_update_source(project_id=pid, source_book_id=9911,
            source_url="file:///reference/publication.txt",domain="file",
            external_book_id="publication-fixture",toc_count=3)
        store.save_source_chapters(project_source_id=source,chapters=[
            {"chapter_index":n,"chapter_title":f"Chapter {n}","chapter_url":f"file:///reference/{n}",
             "source_text":"fixture original","parse_status":"saved"} for n in (1,2,3)])
        for n in (1,3):
            store.save_chapter_translation_edit(project_source_id=source,chapter_index=n,
                translated_html=f"<h1>Глава {n}</h1><p>Fixture body {n}</p>",
                translated_text=f"Глава {n}\nFixture body {n}")
    finally:
        store.close()
    with closing(sqlite3.connect(db)) as conn, conn:
        creator=conn.execute("INSERT INTO boosty_accounts(creator_slug) VALUES('fixture-owner')").lastrowid
        level=conn.execute("INSERT INTO boosty_subscription_levels(account_id,name,price_text) "
                           "VALUES(?,'Fixture level','100')",(creator,)).lastrowid
        posts=[]
        for n in (1,2):
            posts.append(conn.execute("INSERT INTO boosty_posts(project_id,account_id,project_source_id,"
                "part_number,title,first_chapter_index,last_chapter_index,body_text,char_count,"
                "scheduled_at,access_mode,subscription_level_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (pid,creator,source,n,f"Fixture({n})",n,n,"Fixture body",12,
                 f"2031-01-0{n+1}T12:00","subscribers",level)).lastrowid)
    return pid, account, source, creator, level, posts


def invoke(binary,db,site,request,expected=None,ok=True,now="2031-01-01T00:00:00"):
    body={"selection":{"site":site,"request":request},"now":now,"expected":expected}
    result=subprocess.run([binary,str(db)],input=json.dumps(body),encoding="utf-8",
                          capture_output=True,timeout=30)
    assert (result.returncode==0) is ok,(body,result.stdout,result.stderr)
    return json.loads(result.stdout) if ok else result.stderr


def chapter(n, paid=True):
    return {"index":n,"paid":paid,"delayed":False}


def check_rulate(binary,db,pid,account,source):
    req={"account":account,"project":pid,"source":source,"chapters":[chapter(1),chapter(3)],
         "allow_gaps":False,"delay_seconds":0.0,"spread_seconds":0.0}
    blocked=invoke(binary,db,"rulate",req)
    assert not blocked["ready"] and blocked["summary"]["gaps"][0]["chapter_index"]==2
    invoke(binary,db,"rulate",req,blocked["fingerprint"],ok=False)
    req["allow_gaps"]=True
    approved=invoke(binary,db,"rulate",req)
    assert approved["ready"] and len(approved["summary"]["items"])==2
    assert invoke(binary,db,"rulate",req,approved["fingerprint"])==approved
    invoke(binary,db,"rulate",{**req,"account":account+1000},ok=False)
    ad_request={**req,"ads":{"free":True,"paid":False}}
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE projects SET cover_url='/i/book/90/0/900002.jpg' WHERE rulate_book_id=900002")
    ad_review=invoke(binary,db,"rulate",ad_request)
    assert ad_review["summary"]["ads"]["candidates"]==1
    assert ad_review["fingerprint"]!=approved["fingerprint"]
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE projects SET ad_title='Changed ad title' WHERE rulate_book_id=900002")
    invoke(binary,db,"rulate",ad_request,ad_review["fingerprint"],ok=False)
    invoke(binary,db,"rulate",{**req,"chapters":[chapter(1,False),chapter(3)]},
           approved["fingerprint"],ok=False)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE source_chapters SET translated_html='<p>Changed</p>',"
                     "translated_text='Changed' WHERE project_source_id=? AND chapter_index=1",(source,))
    invoke(binary,db,"rulate",req,approved["fingerprint"],ok=False)
    current=invoke(binary,db,"rulate",req)
    assert current["fingerprint"]!=approved["fingerprint"]
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM source_chapters WHERE publish_status<>''").fetchone()[0]==0


def check_boosty(binary,db,pid,creator,level,posts):
    req={"account":creator,"project":pid,"posts":list(reversed(posts))}
    approved=invoke(binary,db,"boosty",req)
    assert approved["ready"] and [r["id"] for r in approved["summary"]["items"]]==posts
    assert approved["summary"]["items"][0]["level_price"]=="100"
    assert invoke(binary,db,"boosty",req,approved["fingerprint"],now="2031-01-01T01:00:00")==approved
    invoke(binary,db,"boosty",req,approved["fingerprint"],ok=False,now="2031-01-04T00:00:00")
    invoke(binary,db,"boosty",{**req,"posts":[posts[0],posts[0]]},ok=False)
    invoke(binary,db,"boosty",{**req,"account":creator+1000},ok=False)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE boosty_subscription_levels SET price_text='200' WHERE id=?",(level,))
    invoke(binary,db,"boosty",req,approved["fingerprint"],ok=False)
    current=invoke(binary,db,"boosty",req)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE boosty_posts SET body_text='Changed body',char_count=12 WHERE id=?",(posts[0],))
    invoke(binary,db,"boosty",req,current["fingerprint"],ok=False)
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM boosty_posts WHERE status<>'ready' OR remote_url<>''").fetchone()[0]==0
        assert conn.execute("SELECT COUNT(*) FROM boosty_publish_events").fetchone()[0]==0


def main():
    binary,root=sys.argv[1:]
    db=Path(root).resolve()/"projects.sqlite3"
    pid,account,source,creator,level,posts=seed(db)
    check_rulate(binary,db,pid,account,source)
    check_boosty(binary,db,pid,creator,level,posts)
    print("PASS publication review: Rulate gaps, access and revisions; Boosty order, level and schedule; no remote or DB publication")


if __name__=="__main__":
    main()
