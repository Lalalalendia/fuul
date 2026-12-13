"""Offline live-batch admission: never approve an eligible provider start."""
from contextlib import closing
import hashlib
import json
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


if __name__=="__main__":
    main()
