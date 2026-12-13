"""Query-only multi-key admission estimate with real copied RPD history."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time

from check_translation_events import prepare, rows
from check_translation_batch import fixtures


def main():
    binary=Path(sys.argv[1]).resolve()
    with tempfile.TemporaryDirectory(prefix="fuul-native-batch-key-review-") as directory:
        root=Path(directory).resolve()
        scope,before=prepare(root)
        gemini=root/"gemini"
        gemini.mkdir(exist_ok=True)
        keys=["AIza"+c*35 for c in "abcd"]
        hashes=[hashlib.sha256(key.encode()).hexdigest() for key in keys]
        settings=gemini/"settings.json"
        records=[{"key":key,"provider":"gemini",
                  "auth_status":{"state":"rejected" if i==2 else "verified"},
                  "status_by_model":{}} for i,key in enumerate(keys)]
        records[3]["status_by_model"]={"gemini-2.5-flash":{"requests":[time.time()]}}
        settings.write_text(json.dumps({"api_keys_with_status":records}),encoding="utf-8")
        ledger=gemini/"rpd_ledger.sqlite3"
        with closing(sqlite3.connect(ledger)) as conn, conn:
            conn.execute("CREATE TABLE request_ledger(request_id TEXT PRIMARY KEY,key_hash TEXT NOT NULL,"
                         "provider TEXT NOT NULL DEFAULT '',model_id TEXT NOT NULL,started_at REAL NOT NULL)")
            for i in range(2):
                conn.executemany("INSERT INTO request_ledger VALUES(?,?,?,?,?)",
                    [(f"fixture-{i}-{j}",hashes[i],"gemini","gemini-2.5-flash",time.time())
                     for j in range(19)])
        files=[settings,ledger,root/"projects.sqlite3"]
        snapshots=[p.read_bytes() for p in files]
        cmd=[str(binary),"--disposable-batch-key-review",str(root),
             *[str(scope[k]) for k in ("account","project","source")]]
        request={"model_id":"gemini-2.5-flash","chapters":[1,2],
                 "selected_keys":hashes,"max_workers":2}

        def review(value,ok=True,command=cmd):
            result=subprocess.run(command,input=json.dumps(value),encoding="utf-8",
                                  capture_output=True,timeout=60)
            assert (result.returncode==0)==ok,(result.returncode,result.stdout,result.stderr)
            assert not any(key in result.stdout+result.stderr for key in keys)
            assert snapshots==[p.read_bytes() for p in files] and rows(root)==before
            if ok:
                return json.loads(result.stdout)
            return None

        plan=review(request)
        assert plan["status"]=="LOCAL_BATCH_KEY_REVIEW"
        assert plan["production_authority"] is False and plan["reservation"] is False
        assert plan["assigned"]==2 and plan["estimated_peak_workers"]==2
        assigned=plan["waves"][0]["assignments"]
        assert {job["key_sha256"] for job in assigned}==set(hashes[:2])
        assert {row["key_sha256"] for row in plan["excluded"]}==set(hashes[2:])
        assert review(request)==plan
        partial=review({**request,"selected_keys":hashes[:1]})
        assert partial["assigned"]==1 and partial["pending"]==[2]
        serial=review({**request,"max_workers":1})
        assert serial["assigned"]==2 and serial["estimated_peak_workers"]==1
        assert len(serial["waves"])==2
        review({**request,"chapters":[1,3]},False)
        review({**request,"selected_keys":[hashes[0],hashes[0]]},False)
        review({**request,"selected_keys":["0"*64]},False)
        review({**request,"model_id":"unlisted"},False)
        review(request,False,[*cmd[:-3],str(scope["account"]+1000),*cmd[-2:]])
        draft_cmd=cmd.copy()
        draft_cmd[1]="--disposable-batch-draft-review"
        selection={**request,"selected_keys":hashes[:2]}
        payload={"selection":selection,"stream":True,"temperature_override":0.2,
                 "custom_prompt":"Translate all selected chapters into Russian."}
        draft=review(payload,command=draft_cmd)
        assert draft["status"]=="LOCAL_BATCH_DRAFT_REVIEW"
        assert draft["production_authority"] is False and draft["reservation"] is False
        raw=draft["draft_json"]
        sha=hashlib.sha256(raw.encode()).hexdigest()
        assert sha==draft["draft_sha256"]
        manifest=json.loads(raw)
        assert manifest["consent"]=="NOT_APPROVED_FOR_SEND"
        assert manifest["reviewed_waves"]==draft["plan"]["waves"]
        assert manifest["selected_keys"]==hashes[:2] and manifest["workers"]==2
        assert manifest["request"]=={"stream":True,"temperature_override":0.2}
        assert manifest["custom_prompt"]==payload["custom_prompt"]
        for actual,expected,detail in zip(manifest["chapters"],fixtures(before),draft["chapter_details"]):
            assert actual["chapter_index"]==expected["chapter_index"]
            assert actual["source_hash"]==expected["source_hash"]
            assert actual["xhtml_sha256"]==expected["xhtml_sha256"]
            assert actual["glossary_sha256"]==detail["glossary"]["revision"]
            assert len(detail["database_revision"])==2 and all(len(r)==64 for r in detail["database_revision"])
            assert actual["database_revision"]==detail["database_revision"]
        assert review(payload,command=draft_cmd)==draft
        blocked=review({**payload,"selection":{**selection,"selected_keys":hashes[:1]}},command=draft_cmd)
        assert blocked["status"]=="LOCAL_BATCH_DRAFT_BLOCKED" and "draft_json" not in blocked
        review({**payload,"custom_prompt":" "},False,draft_cmd)
        review({**payload,"temperature_override":9},False,draft_cmd)
        review({**payload,"selection":{**selection,"chapters":[1,3]}},False,draft_cmd)
        # Exact inert draft must not be interpreted as permission to send.
        live=root/".fuul-translation-live-batch.json"
        live.write_bytes(raw.encode())
        refused=subprocess.run([str(binary),"--disposable-live-batch-events",str(root),
            *cmd[-3:],sha],input="",encoding="utf-8",capture_output=True,timeout=60)
        assert refused.returncode!=0 and "consent" in refused.stderr
        assert rows(root)==before and snapshots==[p.read_bytes() for p in files]
        live.unlink()
        assert not list(root.glob(".fuul-batch-*"))
        assert not list(root.glob(".fuul-translation-*")) or all(
            path.is_file() for path in root.glob(".fuul-translation-*"))
        print("PASS read-only batch key review: real ledger capacities, waves, pending, scope, no provider starts")


if __name__=="__main__":
    main()
