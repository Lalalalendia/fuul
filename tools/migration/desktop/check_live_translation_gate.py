"""Offline negative acceptance for the real Gemini pilot (no provider call)."""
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


def command(binary,root,scope):
    return [str(binary),"--disposable-live-translation-events",str(root),
            *[str(scope[k]) for k in ("account","project","source")],"1"]


def run(cmd, reply, ok):
    result=subprocess.run(cmd,input=reply,encoding="utf-8",capture_output=True,timeout=60)
    assert (result.returncode==0)==ok,(result.returncode,result.stdout,result.stderr)
    return result


def glossary_check(root, scope, review, review_hash, send_draft, draft):
    folder=root/"gemini"/"projects"/f"project_{scope['project']}"
    folder.mkdir(parents=True,exist_ok=True)
    terms=[{"original":"原文","rus":"Оригинал","note":""},
           {"original":"无关词","rus":"Посторонний термин","note":""}]
    path=folder/"project_glossary.json"
    path.write_text(json.dumps(terms,ensure_ascii=False),encoding="utf-8")
    with closing(sqlite3.connect(root/"projects.sqlite3")) as conn, conn:
        conn.executemany("INSERT INTO project_glossary(project_id,original,rus,note) VALUES(?,?,?,?)",
                         [(scope["project"],t["original"],t["rus"],t["note"]) for t in terms])
    version=folder/"glossary_versions.json"
    rules={"原文":[{"scope":["OEBPS/chapters/chapter_000001.xhtml"],"override":{"rus":"Исходник"}}]}
    version.write_text(json.dumps(rules,ensure_ascii=False),encoding="utf-8")
    before=[p.read_bytes() for p in (path,version,root/"projects.sqlite3")]
    summary=json.loads(run(review+[review_hash],"",True).stdout)["glossary"]
    assert summary["terms"]==2 and summary["versioned_terms"]==1
    assert before==[p.read_bytes() for p in (path,version,root/"projects.sqlite3")]
    scoped={**draft,"glossary_sha256":summary["revision"]}
    send_draft(scoped,True)
    receipts=list(root.glob(".fuul-translation-qt-*/glossary_review.json"))
    assert len(receipts)==1
    receipt=json.loads(receipts[0].read_text(encoding="utf-8"))
    assert receipt["revision"]==summary["revision"] and receipt["matched"]==1
    rules["原文"][0]["override"]["rus"]="Изменено"
    version.write_text(json.dumps(rules,ensure_ascii=False),encoding="utf-8")
    stale=send_draft(scoped,False)
    assert "project glossary changed after review" in stale.stderr
    revised=json.loads(run(review+[review_hash],"",True).stdout)["glossary"]
    assert revised["revision"]!=summary["revision"]
    send_draft({**draft,"glossary_sha256":revised["revision"]},True)
    latest=[json.loads(p.read_text(encoding="utf-8"))
            for p in root.glob(".fuul-translation-qt-*/glossary_review.json")]
    matching=[r for r in latest if r["revision"]==revised["revision"]]
    assert len(matching)==1 and matching[0]["matched"]==1
    assert matching[0]["context_sha256"]!=receipt["context_sha256"]
    with closing(sqlite3.connect(root/"projects.sqlite3")) as conn, conn:
        conn.execute("UPDATE project_glossary SET rus='Несогласованное зеркало' WHERE project_id=? AND original=?",
                     (scope["project"],"原文"))
    run(review+[review_hash],"",False)
    with closing(sqlite3.connect(root/"projects.sqlite3")) as conn, conn:
        conn.execute("DELETE FROM project_glossary WHERE project_id=?",(scope["project"],))
    path.unlink()
    version.unlink()


def main():
    binary=Path(sys.argv[1]).resolve()
    with tempfile.TemporaryDirectory(prefix="fuul-native-live-gate-") as directory:
        root=Path(directory).resolve()
        scope,before=prepare(root)
        gemini=root/"gemini"
        gemini.mkdir(exist_ok=True)
        # Rejected synthetic credentials ensure no provider can be admitted.
        key="AIza"+"a"*35
        settings=gemini/"settings.json"
        settings.write_text(json.dumps({"api_keys_with_status":[{"key":key,"provider":"gemini",
            "auth_status":{"state":"rejected"},"status_by_model":{}}]}),encoding="utf-8")
        ledger=gemini/"rpd_ledger.sqlite3"
        with closing(sqlite3.connect(ledger)) as conn, conn:
            conn.execute("CREATE TABLE request_ledger(request_id TEXT PRIMARY KEY,key_hash TEXT NOT NULL,"
                         "provider TEXT NOT NULL DEFAULT '',model_id TEXT NOT NULL,started_at REAL NOT NULL)")
        config={"consent":"SEND_SELECTED_CHAPTER_TO_GEMINI_ONCE",**{k:scope[k] for k in
            ("account","project","source")},"chapter":1,"source_hash":scope["source_hash"],
            "xhtml_sha256":hashlib.sha256(scope["xhtml"].encode()).hexdigest(),
            "model_id":"gemini-2.5-flash","key_sha256":hashlib.sha256(key.encode()).hexdigest(),
            "request":{"stream":False,"temperature":0.2},"proxy":{"enabled":False},
            "custom_prompt":"Translate the isolated fixture into Russian.","glossary_context":"","glossary":[]}
        path=root/".fuul-translation-live.json"
        def write(value):
            path.write_text(json.dumps(value),encoding="utf-8")
        cmd=command(binary,root,scope)
        run(cmd,"",False)  # missing explicit admission
        write({**config,"consent":"not-approved"})
        run(cmd,"",False)
        write({**config,"model_id":"unlisted-model"})
        run(cmd,"",False)
        write({**config,"account":scope["account"]+1000})
        run(cmd,"",False)
        write(config)
        review=cmd.copy()
        review[1]="--disposable-live-key-review"
        review_hash=hashlib.sha256(path.read_bytes()).hexdigest()
        second="AIza"+"b"*35
        second_hash=hashlib.sha256(second.encode()).hexdigest()
        rejected=json.loads(settings.read_text(encoding="utf-8"))
        extra={"key":second,"provider":"gemini","auth_status":{"state":"verified"},"status_by_model":{}}
        settings.write_text(json.dumps({"api_keys_with_status":[*rejected["api_keys_with_status"],extra]}),
                            encoding="utf-8")
        with closing(sqlite3.connect(ledger)) as conn, conn:
            conn.execute("INSERT INTO request_ledger VALUES(?,?,?,?,?)",
                         ("review-fixture",second_hash,"gemini","gemini-2.5-flash",time.time()))
        snapshots=[p.read_bytes() for p in (settings,ledger,root/"projects.sqlite3")]
        result=run(review+[review_hash],"",True)
        data=json.loads(result.stdout)
        assert data["status"]=="LOCAL_KEY_REVIEW" and data["production_authority"] is False
        assert key not in result.stdout+result.stderr and second not in result.stdout+result.stderr
        by_hash={row["key_sha256"]:row for row in data["keys"]}
        assert not by_hash[config["key_sha256"]]["models"]["gemini-2.5-flash"]["eligible"]
        assert by_hash[second_hash]["models"]["gemini-2.5-flash"]["remaining"]==19
        assert by_hash[second_hash]["models"]["gemini-2.5-flash"]["eligible"]
        assert snapshots==[p.read_bytes() for p in (settings,ledger,root/"projects.sqlite3")]
        run(review+["0"*64],"",False)
        reviewed=cmd.copy()
        reviewed[1]="--disposable-live-reviewed-translation-events"
        approved=hashlib.sha256(path.read_bytes()).hexdigest()
        run(reviewed,"",False)  # missing review digest
        run(reviewed+["0"*64],"",False)
        write({**config,"custom_prompt":"Changed after review."})
        stale=run(reviewed+[approved],"",False)
        assert "live pilot review changed" in stale.stderr
        write(config)
        checked=run(reviewed+[approved],"cancel\n",True)
        assert json.loads(checked.stdout.splitlines()[-1])["status"]=="CANCELLED"
        draft_cmd=cmd.copy()
        draft_cmd[1]="--disposable-live-draft-translation-events"
        def send_draft(value, ok, wrong_hash=False):
            payload=json.dumps(value,ensure_ascii=True,separators=(",",":"))
            digest=hashlib.sha256(payload.encode()).hexdigest()
            return run(draft_cmd+[approved,"0"*64 if wrong_hash else digest],
                       payload+"\ncancel\n",ok)
        draft={"model_id":"gemini-2.5-flash-lite","request":{"stream":True,
            "temperature":0.2,"temperature_override":0.6},"custom_prompt":"Edited native prompt."}
        send_draft(draft,False,wrong_hash=True)
        send_draft({**draft,"account":scope["account"]},False)
        send_draft({**draft,"model_id":"unlisted-model"},False)
        send_draft({**draft,"custom_prompt":""},False)
        send_draft({**draft,"key_sha256":"0"*64},False)
        accepted=send_draft({**draft,"key_sha256":second_hash},True)
        assert json.loads(accepted.stdout.splitlines()[-1])["status"]=="CANCELLED"
        assert hashlib.sha256(path.read_bytes()).hexdigest()==approved
        glossary_check(root,scope,review,review_hash,send_draft,{**draft,"key_sha256":second_hash})
        cancelled=run(cmd,"cancel\n",True)
        terminal=json.loads(cancelled.stdout.splitlines()[-1])
        assert terminal["status"]=="CANCELLED" and terminal["provider_mode"]=="live"
        assert not list(root.glob(".fuul-live-*.json"))
        settings.write_text(json.dumps(rejected),encoding="utf-8")
        with closing(sqlite3.connect(ledger)) as conn, conn:
            conn.execute("DELETE FROM request_ledger WHERE request_id='review-fixture'")
        write({**config,"source_hash":"0"*64})
        run(cmd,"continue\n",False)
        write(config)
        result=run(cmd,"continue\n",False)  # rejected key, no HTTP
        assert key not in result.stdout+result.stderr
        assert not list(root.glob(".fuul-live-*.json"))
        hold=root/(".fuul-live-{account}-{project}-{source}-1.json".format(**scope))
        hold.write_text('{"status":"HOLD_BEFORE_PROVIDER"}',encoding="utf-8")
        blocked=run(cmd,"continue\n",False)
        assert "prior live attempt" in blocked.stderr
        assert rows(root)==before
        with closing(sqlite3.connect(ledger)) as conn:
            assert conn.execute("SELECT COUNT(*) FROM request_ledger").fetchone()==(0,)
        print("PASS live Gemini gate: explicit scoped consent, catalogue, cancellation, rejected key, durable retry fence; zero provider starts")


if __name__=="__main__":
    main()
