"""Native Boosty account migration and explicit pre-browser admission; no live sends."""
from contextlib import closing
from datetime import datetime, timezone
import json
import os
import sqlite3
import subprocess


def exercise_boosty(program, root, env, target, owner, project, creator, review):
    bridge=program/("desktop_read_bridge"+(".exe" if os.name=="nt" else ""))
    db=target/"projects.sqlite3"
    def call(mode,args,payload,ok=True):
        result=subprocess.run([str(bridge),mode,str(target),*map(str,args)],
            env=env,input=(json.dumps(payload)+"\ncancel\n").encode(),
            capture_output=True,timeout=120)
        assert (result.returncode==0)==ok,(mode,result.stderr)
        return [json.loads(line) for line in result.stdout.splitlines()] if ok else []
    def accounts():
        return call("--workspace-boosty-accounts",[],{"action":"list"})[0]["accounts"]
    with closing(sqlite3.connect(db)) as conn:
        old_posts=conn.execute("SELECT * FROM boosty_posts ORDER BY id").fetchall()
        old_levels=conn.execute("SELECT * FROM boosty_subscription_levels ORDER BY id").fetchall()
    old=next(row for row in accounts() if row["id"]==creator)
    assert not old["native_profile"] and "profile_dir" not in old
    patch={"action":"replace","account":creator,"creator":"preview-fixture",
           "expected":old["revision"],"consent":"REPLACE_WITH_FRESH_BOOSTY_PROFILE"}
    call("--workspace-boosty-accounts",[],{**patch,"expected":"0"*64},False)
    assert call("--workspace-boosty-accounts",[],patch)[0]["status"]=="PROFILE_CREATED"
    call("--workspace-boosty-accounts",[],patch,False)
    created={"action":"create","creator":"another-fixture","consent":"CREATE_NATIVE_BOOSTY_PROFILE"}
    new=call("--workspace-boosty-accounts",[],created)[0]["account"]
    assert new!=creator
    call("--workspace-boosty-accounts",[],created,False)
    assert next(row for row in accounts() if row["id"]==creator)["native_profile"]
    profile=root/"fuul-native-boosty-profiles"/"boosty_preview-fixture"
    assert profile.is_dir() and (profile/".my_project_profile.json").is_file()
    driver=root/"nonexistent-driver"
    events=call("--workspace-boosty-profile",[creator,driver],{"consent":"OPEN_BOOSTY_PROFILE_ONLY"})
    assert events[0]=={"event":"boosty_admit","done":0,"total":1}
    assert events[-1]["status"]=="CANCELLED" and events[-1]["worker_closed"]
    call("--workspace-boosty-profile",[creator,driver],{"consent":"wrong"},False)
    evidence={"creator":"preview-fixture","owner_link":"#synthetic-owner",
        "post_root":"#synthetic-post","post_title":".synthetic-title","post_schedule":".synthetic-schedule",
        "reference_url":"https://boosty.to/preview-fixture/posts/00000000000000000000000000000001",
        "reference_title":"Synthetic reference","reference_schedule":"2099-01-02T12:00"}
    clock={"timezone":"UTC","now":datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")}
    check={**clock,"evidence":evidence,"consent":"VERIFY_BOOSTY_REFERENCE_ONLY"}
    events=call("--workspace-boosty-check",[creator,driver],check)
    assert events[-1]["status"]=="CANCELLED"
    call("--workspace-boosty-check",[creator,driver],{**check,"evidence":{**evidence,"owner_link":""}},False)
    call("--workspace-boosty-check",[creator,driver],{**check,"evidence":{**evidence,"creator":"other"}},False)
    selection={"account":creator,"project":project,"posts":[row["id"] for row in review["summary"]["items"]]}
    request={**clock,"evidence":evidence,"selection":selection,"expected":review["fingerprint"],
        "consent":"PUBLISH_VERIFIED_BOOSTY_QUEUE"}
    events=call("--workspace-boosty-publish",[owner,project,driver],request)
    assert events[0]=={"event":"boosty_admit","done":0,"total":len(selection["posts"])}
    assert events[-1]["status"]=="CANCELLED" and events[-1]["saved"]==0 and events[-1]["worker_closed"]
    call("--workspace-boosty-publish",[owner+100000,project,driver],request,False)
    call("--workspace-boosty-publish",[owner,project,driver],{**request,"expected":"0"*64},False)
    call("--workspace-boosty-publish",[owner,project,driver],{**request,"timezone":"invalid"},False)
    assert not (profile/".lock").exists()
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT * FROM boosty_posts ORDER BY id").fetchall()==old_posts
        assert conn.execute("SELECT * FROM boosty_subscription_levels ORDER BY id").fetchall()==old_levels
        assert conn.execute("SELECT auth_status FROM boosty_accounts WHERE id=?",(creator,)).fetchone()==("new",)
    print("PASS ordinary Boosty isolated profile creation/rebinding, exact queue review, foreign/invalid refusal, pre-browser cancellation")
