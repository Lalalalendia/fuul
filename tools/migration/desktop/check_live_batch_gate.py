"""Offline live-batch admission: never approve an eligible provider start."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

from check_translation_events import prepare, rows
from check_translation_batch import fixtures


def digest(value):
    return hashlib.sha256(value).hexdigest()


def main():
    binary=Path(sys.argv[1]).resolve()
    with tempfile.TemporaryDirectory(prefix="fuul-native-live-batch-") as directory:
        root=Path(directory).resolve()
        scope,before=prepare(root)
        gemini=root/"gemini"
        gemini.mkdir(exist_ok=True)
        keys=["AIza"+c*35 for c in "ab"]
        hashes=[digest(key.encode()) for key in keys]
        settings=gemini/"settings.json"
        records=[{"key":key,"provider":"gemini","auth_status":{"state":"verified"},
                  "status_by_model":{}} for key in keys]
        settings.write_text(json.dumps({"api_keys_with_status":records}),encoding="utf-8")
        ledger=gemini/"rpd_ledger.sqlite3"
        with closing(sqlite3.connect(ledger)) as conn, conn:
            conn.execute("CREATE TABLE request_ledger(request_id TEXT PRIMARY KEY,key_hash TEXT NOT NULL,"
                         "provider TEXT NOT NULL DEFAULT '',model_id TEXT NOT NULL,started_at REAL NOT NULL)")
        ids={k:scope[k] for k in ("account","project","source")}
        chapters=[]
        for row in fixtures(before):
            chapter=row["chapter_index"]
            payload=json.dumps([[*ids.values(),chapter],[],[],[]],separators=(",",":")).encode()
            chapters.append({k:row[k] for k in ("chapter_index","source_hash","xhtml_sha256")}
                            |{"glossary_sha256":digest(payload)})
        manifest={"consent":"SEND_SELECTED_BATCH_TO_GEMINI_ONCE",**ids,
                  "model_id":"gemini-2.5-flash","selected_keys":hashes,"workers":2,
                  "request":{"stream":False,"temperature":0.2},"proxy":{"enabled":False},
                  "custom_prompt":"Translate the isolated fixture into Russian.","chapters":chapters[:2]}
        path=root/".fuul-translation-live-batch.json"
        cmd=[str(binary),"--disposable-live-batch-events",str(root),*map(str,ids.values())]

        def run(value,ok=False,reply="",wrong_hash=False):
            path.write_text(json.dumps(value),encoding="utf-8")
            sha="0"*64 if wrong_hash else digest(path.read_bytes())
            result=subprocess.run(cmd+[sha],input=reply,encoding="utf-8",
                                  capture_output=True,timeout=60)
            assert (result.returncode==0)==ok,(result.returncode,result.stdout,result.stderr)
            assert not any(key in result.stdout+result.stderr for key in keys)
            assert rows(root)==before
            with closing(sqlite3.connect(ledger)) as conn:
                assert conn.execute("SELECT COUNT(*) FROM request_ledger").fetchone()==(0,)
            return result

        run(manifest,wrong_hash=True)
        run({**manifest,"consent":"not-approved"})
        run({**manifest,"account":ids["account"]+100})
        run({**manifest,"model_id":"unknown"})
        run({**manifest,"chapters":chapters})
        run({**manifest,"chapters":[{**chapters[0],"source_hash":"0"*64},chapters[1]]})
        run({**manifest,"chapters":[chapters[0],{**chapters[1],"glossary_sha256":"0"*64}]})
        held=root/(".fuul-live-{account}-{project}-{source}-2.json".format(**ids))
        held.write_text('{"status":"HOLD_BEFORE_PROVIDER"}',encoding="utf-8")
        result=run(manifest)
        assert "prior live attempt" in result.stderr
        held.unlink()
        for row in records:
            row["auth_status"]["state"]="rejected"
        settings.write_text(json.dumps({"api_keys_with_status":records}),encoding="utf-8")
        result=run(manifest)
        assert "insufficient known local quota" in result.stderr
        for row in records:
            row["auth_status"]["state"]="verified"
        settings.write_text(json.dumps({"api_keys_with_status":records}),encoding="utf-8")
        result=run(manifest,True,"cancel\n")
        receipt=json.loads(result.stdout.splitlines()[-1])
        assert receipt["status"]=="BATCH_CANCELLED" and receipt["done"]==0
        assert receipt["worker_closed"] is True and receipt["production_authority"] is False
        assert receipt["provider_mode"]=="live" and receipt["automatic_retry"] is False
        assert not list(root.glob(".fuul-live-*.json"))
        assert not list(root.glob(".fuul-batch-*"))
        print("PASS live batch: exact consent, scoped revisions, key capacity, shared retry fence, zero provider starts")
        recovery_check(binary,root,ids,manifest,before,ledger)


def recovery_check(binary,root,ids,manifest,before,ledger):
    # A recorded transport creates the same durable local artifacts, without HTTP.
    path=root/".fuul-translation-live-batch.json"
    sha=digest(path.read_bytes())
    repo=Path(__file__).resolve().parents[3]
    env={**os.environ,"FUUL_LIVE_RECOVERY_FIXTURE":str(root)}
    subprocess.run(["cargo","+1.100.1","test","--manifest-path",str(repo/"rust/Cargo.toml"),
                    "--locked","-p","fuul-application-core","--lib",
                    "desktop_live_translation::tests::stage_recorded_recovery",
                    "--","--ignored","--exact","--nocapture"],env=env,check=True,timeout=420)
    journal=root/f".fuul-batch-{sha}"
    journal.mkdir()
    (journal/"manifest.json").write_text(json.dumps({"version":1,"scope":list(ids.values()),
        "manifest_sha256":sha,"total":len(manifest["chapters"])}),encoding="utf-8")
    cmd=[str(binary),"--disposable-live-batch-recover",str(root),*map(str,ids.values()),sha]
    workspace=root/".fuul-translation-recovery-recorded"
    outcome=workspace/"live_outcome.json"
    original=outcome.read_bytes()
    ledger_before=ledger.read_bytes()
    settings=root/"gemini"/"settings.json"
    # Recovery must work with neither credentials nor the real ledger available.
    settings.unlink()
    ledger.unlink()

    def recover(reply=""):
        result=subprocess.run(cmd,input=reply,encoding="utf-8",capture_output=True,timeout=60)
        assert result.returncode==0,(result.stdout,result.stderr)
        receipt=json.loads(result.stdout.splitlines()[-1])
        assert receipt["provider_starts"]==0 and receipt["provider_mode"]=="live_recovery"
        assert not settings.exists() and not ledger.exists()
        return receipt

    outcome.unlink()
    assert recover()["status"]=="BATCH_HELD"
    assert rows(root)==before
    outcome.write_bytes(original)
    tampered=json.loads(original)
    tampered["revision_id"]=999999
    outcome.write_text(json.dumps(tampered),encoding="utf-8")
    assert recover()["status"]=="BATCH_HELD"
    assert rows(root)==before
    outcome.write_bytes(original)
    assert recover("cancel\n")["status"]=="BATCH_CANCELLED"
    assert rows(root)==before
    receipt=recover("continue\n")
    assert receipt["status"]=="BATCH_RECOVERY_PENDING" and receipt["done"]==1
    after=rows(root)
    assert after[0]["translation_quality_status"]=="deterministic_accepted"
    assert after[1:]==before[1:]
    assert recover()["done"]==1 and rows(root)==after
    ledger.write_bytes(ledger_before)
    with closing(sqlite3.connect(ledger)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM request_ledger").fetchone()==(0,)
    print("PASS retained completed response: missing/tampered outcome held, cancel, ordered local import, no credentials")
    partial_review(binary,root,ids,sha,env,repo,after,ledger,settings)


def partial_review(binary,root,ids,sha,env,repo,before,ledger,settings):
    # The second, incomplete response is retained via the real primary checkpoint.
    env={**env,"FUUL_STAGE_PARTIAL":"1"}
    subprocess.run(["cargo","+1.100.1","test","--manifest-path",str(repo/"rust/Cargo.toml"),
                    "--locked","-p","fuul-application-core","--lib",
                    "desktop_live_translation::tests::stage_recorded_recovery",
                    "--","--ignored","--exact","--nocapture"],env=env,check=True,timeout=420)
    ledger_before=ledger.read_bytes()
    ledger.unlink()
    workspace=root/".fuul-translation-recovery-partial"
    checkpoint=workspace/"primary_coverage.db"
    original=checkpoint.read_bytes()
    cmd=[str(binary),"--disposable-live-batch-repair-review",str(root),*map(str,ids.values()),sha]

    def review(ok=True):
        result=subprocess.run(cmd,input="",encoding="utf-8",capture_output=True,timeout=60)
        assert (result.returncode==0)==ok,(result.stdout,result.stderr)
        assert rows(root)==before and not ledger.exists() and not settings.exists()
        if ok:
            return json.loads(result.stdout.splitlines()[-1])
        return None

    result=review()
    assert result["status"]=="LOCAL_REPAIR_REVIEW" and result["chapter_index"]==2
    assert result["provider_starts"]==0 and result["done"]==1
    assert result["plan"]["status"]=="DEFERRED" and result["plan"]["debt_count"]>0
    assert result["plan"]["retained_segments"]>0 and result["plan"]["missing_atom_count"]>0
    assert review()==result and checkpoint.read_bytes()==original
    strict=result["plan"]["strict_missing"]
    assert strict["status"]=="REVIEW_READY"
    pack=strict["pack"]
    assert pack["kind"]=="missing" and len(pack["items"])==1
    item=pack["items"][0]
    missing=item["payload"]["atom_ids"]
    assert missing==result["plan"]["missing_atom_ids"] and len(missing)==1
    candidate={"debt_id":item["work_id"],"segments":[{"segment_id":"repair-one",
                "covers":missing,"translation":"За окном наступил вечер."}]}
    replay_cmd=cmd.copy()
    replay_cmd[1]="--disposable-live-batch-repair-replay"

    def replay(value,ok=True):
        reply={"pack_sha256":strict["pack_sha256"],"response":json.dumps(value,ensure_ascii=False)}
        result=subprocess.run(replay_cmd,input=json.dumps(reply),encoding="utf-8",
                              capture_output=True,timeout=60)
        assert (result.returncode==0)==ok,(result.stdout,result.stderr)
        assert rows(root)==before and checkpoint.read_bytes()==original
        assert not ledger.exists() and not settings.exists()
        if ok:
            return json.loads(result.stdout.splitlines()[-1])
        return None

    invalid={**candidate,"segments":[{**candidate["segments"][0],"covers":["000000",*missing]}]}
    replay(invalid,False)
    replay({**candidate,"debt_id":"unapproved"},False)
    accepted=replay(candidate)
    assert accepted["status"]=="LOCAL_REPAIR_REPLAY"
    assert accepted["plan"]["status"]=="READY_FOR_REVIEW"
    assert accepted["plan"]["preserved_segments"]==result["plan"]["retained_segments"]
    assert accepted["plan"]["missing_atom_count"]==0 and accepted["plan"]["provider_starts"]==0
    assert replay(candidate)==accepted
    checkpoint.write_bytes(b"corrupt")
    review(False)
    checkpoint.write_bytes(original)
    assert review()==result
    ledger.write_bytes(ledger_before)
    print("PASS partial retained coverage: deterministic local debt planning, corrupt snapshot held, no provider starts")


if __name__=="__main__":
    main()
