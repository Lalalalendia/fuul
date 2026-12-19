"""Offline Erolate parity: original Python schema, actual native local bridge."""
from contextlib import closing
import json
import sqlite3
import subprocess

from full_cycle_app.erolate.repository import ErolateStore
from full_cycle_app.erolate.core import confident_matches


TABLES = ("erolate_links", "erolate_books", "erolate_matches", "erolate_ad_log")


def snapshot(path):
    with closing(sqlite3.connect(path)) as db:
        return {name: db.execute(f"SELECT * FROM {name} ORDER BY rowid").fetchall()
                for name in TABLES}


def exercise_erolate(bridge, env, root, publication):
    main = root / "projects.sqlite3"
    sidecar = root / "erolate.sqlite3"
    with closing(sqlite3.connect(main)) as db:
        project, owner = db.execute(
            "SELECT id,account_id FROM projects WHERE rulate_book_id=900005").fetchone()
        foreign_project, foreign = db.execute(
            "SELECT id,account_id FROM projects WHERE account_id>0 AND account_id<>? LIMIT 1",
            (owner,)).fetchone()
    assert not sidecar.exists()
    # Seed *only* the disposable copy via the frozen original repository.
    legacy = ErolateStore(main)
    try:
        link = legacy.add_link(rulate_account_id=owner, erolate_user_id=559, erolate_login="fixture")
        other = legacy.add_link(rulate_account_id=foreign, erolate_user_id=560, erolate_login="other")
        legacy.sync_books(link, [{"book_id":2052,"title":"First"}, {"book_id":2130,"title":"Second"}])
        legacy.sync_books(other, [{"book_id":3000,"title":"Foreign"}])
        legacy.set_book_excluded(link, 2130, True)
        legacy.set_match(link, project, 2052)
        legacy.mark_ad(link_id=link, project_id=project, rulate_chapter_id=9876,
                       erolate_book_id=2052, html_hash="old", status="review",
                       advertised_book_ids=[2052,2130], error="retained receipt")
    finally:
        legacy.close()
    original = snapshot(main)

    def call(payload, ok=True, account=owner):
        result = subprocess.run([str(bridge),"--workspace-erolate",str(root),str(account)],
                                env=env,input=(json.dumps(payload)+"\n").encode(),
                                capture_output=True,timeout=180)
        assert (result.returncode==0)==ok,(payload,result.stderr,result.stdout)
        if ok:
            value=json.loads(result.stdout)
            assert value["remote_requests"]==0
            return value
        assert not result.stdout, result.stdout

    def status(account=owner, selected=link):
        return call({"action":"status","link":selected}, account=account)

    consent="SAVE_LOCAL_EROLATE_STATE"
    init={"action":"initialize","consent":"INITIALIZE_EROLATE_LEDGER"}
    first=status(selected=None)
    assert first["state"]=="initialize_required" and first["legacy_present"]
    assert not first["sidecar_present"] and not sidecar.exists()
    call({"action":"initialize","consent":"wrong"},False)
    assert not sidecar.exists()
    assert call(init)["status"]=="READY"
    assert snapshot(sidecar)==original
    assert snapshot(main)==original
    first=status()
    assert first["state"]=="ready" and [row["id"] for row in first["links"]]==[link]
    assert first["selected"]["receipt_counts"]==[{"status":"review","count":1}]
    assert first["selected"]["matches"][0]["book_id"]==2052
    assert status(foreign,other)["selected"]["books"][0]["book_id"]==3000
    call({"action":"status","link":other},False)
    call(init)
    assert snapshot(sidecar)==original
    new=call({"action":"add_link","user_id":561,"login":"local","consent":consent})["link"]
    assert new not in (link,other)
    call({"action":"add_link","user_id":561,"login":"duplicate","consent":consent},False)
    call({"action":"add_link","user_id":0,"login":"wrong","consent":consent},False)
    change={"action":"exclude","link":link,"book":2130,"expected":True,
            "excluded":False,"consent":consent}
    call({**change,"link":other},False)
    call(change)
    call(change,False)
    current=status()["selected"]
    old_revision=first["selected"]["catalog_revision"]
    assert current["catalog_revision"]!=old_revision
    replacement={"action":"match","link":link,"project":project,"book":2130,
                 "expected":2052,"consent":consent}
    call({**replacement,"project":foreign_project},False)
    call({**replacement,"expected":None},False)
    call(replacement)
    call(replacement,False)
    call({"action":"unmatch","link":link,"project":project,"expected":2130,"consent":consent})
    assert status()["selected"]["matches"]==[]
    call({"action":"match","link":link,"project":project,"book":2052,"expected":None,"consent":consent})
    current=status()["selected"]
    upload={"action":"import_catalog","link":link,"expected":current["catalog_revision"],
            "consent":"IMPORT_REVIEWED_EROLATE_CATALOG",
            "books":[{"book_id":2052,"title":"First revised"},{"book_id":4000,"title":"New"}]}
    call({**upload,"expected":old_revision},False)
    call({**upload,"books":[]},False)
    call({**upload,"books":[upload["books"][0]]*2},False)
    call({**upload,"link":other},False)
    assert status()["selected"]==current
    assert call(upload)["count"]==2
    selected=status()["selected"]
    rows={r["book_id"]:r for r in selected["books"]}
    assert rows[2130]["active"]==0 and rows[4000]["active"]==1
    assert rows[2052]["title"]=="First revised"
    assert selected["link"]["last_sync_at"]==current["link"]["last_sync_at"]
    # Automatic matching uses a separate link: preserve the manual pair and
    # compare the native plan with the frozen Python oracle.
    local = status(selected=new)
    title = next(row["title_ru"] for row in local["projects"] if row["id"] == project)
    catalog = {"action":"import_catalog","link":new,
               "expected":local["selected"]["catalog_revision"],
               "consent":"IMPORT_REVIEWED_EROLATE_CATALOG",
               "books":[{"book_id":5001,"title":title.upper()},
                        {"book_id":5002,"title":title}]}
    call(catalog)
    preview = {"action":"auto_preview","link":new}
    before_auto = snapshot(sidecar)
    ambiguous = call(preview)
    assert ambiguous["candidates"] == []
    assert snapshot(sidecar) == before_auto
    save = {"action":"auto_save","link":new,"expected":ambiguous["fingerprint"],
            "consent":"SAVE_REVIEWED_EROLATE_AUTO_MATCHES"}
    call(save,False)
    call({**preview,"link":other},False)
    exclusion = {"action":"exclude","link":new,"book":5002,"expected":False,
                 "excluded":True,"consent":consent}
    call(exclusion)
    state = status(selected=new)
    expected_pairs = confident_matches(state["projects"],
        [row for row in state["selected"]["books"] if row["active"] and not row["excluded"]])
    reviewed = call(preview)
    assert reviewed["candidates"] == expected_pairs == [
        {"project_id":project,"erolate_book_id":5001,"confidence":1.0}]
    save["expected"] = reviewed["fingerprint"]
    call({**exclusion,"expected":True,"excluded":False})
    call(save,False)
    call(exclusion)
    save["expected"] = call(preview)["fingerprint"]
    call({**save,"consent":"wrong"},False)
    assert call(save)["count"] == 1
    assert status(selected=new)["selected"]["matches"][0]["origin"] == "auto"
    assert call(preview)["candidates"] == []
    call(save,False)
    assert status()["selected"] == selected
    print("PASS Erolate automatic match: Python oracle, ambiguity, stale plan, exclusion and preserved manual link")
    # Preserve the legacy receipt even after catalog refresh/remapping.
    assert snapshot(sidecar)["erolate_ad_log"]==original["erolate_ad_log"]
    assert snapshot(main)==original
    # Missing receipt plus two nonempty ledgers is ambiguous; no merge or overwrite.
    before=snapshot(sidecar)
    with closing(sqlite3.connect(sidecar)) as db, db:
        receipt=db.execute("SELECT * FROM sidecar_imports WHERE name='erolate_from_projects_v1'").fetchone()
        db.execute("DELETE FROM sidecar_imports WHERE name='erolate_from_projects_v1'")
    try:
        assert status(selected=None)["state"]=="initialize_required"
        call(init,False)
        assert snapshot(sidecar)==before
    finally:
        with closing(sqlite3.connect(sidecar)) as db, db:
            db.execute("INSERT INTO sidecar_imports VALUES(?,?)",receipt)
    assert status()["selected"]==selected
    assert snapshot(main)==original
    # Cancel before the nonexistent driver can be launched.
    before_browser = snapshot(sidecar)
    def sync_admission(payload, ok=True, account=owner):
        result = subprocess.run([str(bridge),"--workspace-erolate-sync",str(root),str(account),
                                 str(root/"must-not-launch-driver")], env=env,
                                input=(json.dumps(payload)+"\ncancel\n").encode(),
                                capture_output=True,timeout=60)
        assert (result.returncode==0)==ok,(payload,result.stdout,result.stderr)
        if ok:
            return [json.loads(line) for line in result.stdout.splitlines()]
        assert not result.stdout
        return []
    request={"consent":"READ_REVIEWED_EROLATE_CATALOG","link":link,"user":559,
             "expected":selected["catalog_revision"]}
    assert sync_admission(request)==[
        {"event":"erolate_catalog_admit","done":0,"total":1},
        {"event":"erolate_catalog_finished","status":"CANCELLED","account":owner,
         "link":link,"observed":False,"remote_writes":0,"persisted":False}]
    sync_admission({**request,"expected":"0"*64},False)
    sync_admission({**request,"user":560},False)
    sync_admission(request,False,account=foreign)
    sync_admission({**request,"consent":"wrong"},False)
    assert snapshot(sidecar)==before_browser
    print("PASS Erolate browser admission: cancellation, stale identity and foreign account refusal before browser")
    from workspace_erolate_ads_probe import exercise_ad_preview
    exercise_ad_preview(call, main, sidecar, owner, link, new, other, project, foreign_project,
                        bridge, env, root, publication)
    assert snapshot(sidecar)==before_browser
    assert snapshot(main)==original
    # Existing verified backup policy includes the actual separate ledger.
    import zipfile
    included = False
    for path in (root/"db_backups").glob("*.zip"):
        with zipfile.ZipFile(path) as archive:
            included |= "files/erolate.sqlite3" in archive.namelist()
    assert included
    print("PASS Erolate Python sidecar migration, original rows retained, scoped local catalog/matches, stale/empty refusal, receipt preservation")
