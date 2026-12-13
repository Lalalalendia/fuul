"""Native Qt batch acceptance with recorded transport and independent SQLite readback."""
from contextlib import closing
import hashlib
import json
import sqlite3
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from check_translation_events import prepare, rows
from check_translation_batch import fixtures


def provider_fixture(root):
    gemini=root/"gemini"
    gemini.mkdir(exist_ok=True)
    keys=["AIza"+c*35 for c in "abc"]
    settings=gemini/"settings.json"
    settings.write_text(json.dumps({"api_keys_with_status":[
        {"key":key,"provider":"gemini","auth_status":{"state":"rejected" if i==2 else "verified"},
         "status_by_model":{}} for i,key in enumerate(keys)]}),encoding="utf-8")
    ledger=gemini/"rpd_ledger.sqlite3"
    with closing(sqlite3.connect(ledger)) as conn, conn:
        conn.execute("CREATE TABLE request_ledger(request_id TEXT PRIMARY KEY,key_hash TEXT NOT NULL,"
                     "provider TEXT NOT NULL DEFAULT '',model_id TEXT NOT NULL,started_at REAL NOT NULL)")
    provider_before=[settings.read_bytes(),ledger.read_bytes()]
    return keys,settings,ledger,provider_before


def live_probe(gui,bridge,batch,output):
    output.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="fuul-native-batch-live-gui-") as directory:
        root=Path(directory).resolve()
        scope,before=prepare(root)
        keys,settings,ledger,provider_before=provider_fixture(root)
        env={**os.environ,"FULL_CYCLE_DATA_DIR":str(root)}
        if os.name!="nt":
            env["QT_QPA_PLATFORM"]="offscreen"
        result=subprocess.run([str(gui),"--backend",str(bridge),"--database",str(root/"projects.sqlite3"),
            "--translation-batch-executor",str(batch),"--translation-batch-live-pilot",
            "--translation-batch-test",str(output)],env=env,capture_output=True,timeout=300)
        assert result.returncode==0,(result.returncode,result.stdout[-8000:],result.stderr[-8000:])
        assert "PASS native live batch approval and cancellation before send" in (output/"result.txt").read_text(encoding="utf-8")
        path=root/".fuul-translation-live-batch.json"
        raw=path.read_bytes()
        manifest=json.loads(raw)
        assert manifest["consent"]=="SEND_SELECTED_BATCH_TO_GEMINI_ONCE"
        assert manifest["model_id"]=="gemini-2.5-flash" and manifest["workers"]==2
        assert [row["chapter_index"] for row in manifest["chapters"]]==[1,2]
        assert [manifest[k] for k in ("account","project","source")]==[scope[k] for k in ("account","project","source")]
        assert len(manifest["reviewed_waves"])==1
        assert all(len(row["database_revision"])==2 for row in manifest["chapters"])
        assert manifest["selected_keys"] and all(len(key)==64 for key in manifest["selected_keys"])
        assert rows(root)==before and provider_before==[settings.read_bytes(),ledger.read_bytes()]
        assert not list(root.glob(".fuul-live-*.json")) and not list(root.glob(".fuul-batch-*"))
        assert not any(key.encode() in raw+result.stdout+result.stderr for key in keys)
        print("PASS Qt live approval, default refusal, explicit first-send cancellation, immutable manifest, zero requests")


def main():
    gui, bridge, batch, output = (Path(arg).resolve() for arg in sys.argv[1:])
    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="fuul-native-batch-gui-") as directory:
        root=Path(directory).resolve()
        scope,before=prepare(root)
        chapters=fixtures(before)[:2]
        manifest={k:scope[k] for k in ("account","project","source")}
        manifest.update(chapters=chapters,workers=2)
        path=root/".fuul-translation-batch.json"
        path.write_text(json.dumps(manifest,ensure_ascii=False),encoding="utf-8")
        original=path.read_bytes()
        digest=hashlib.sha256(original).hexdigest()
        wrong=subprocess.run([str(batch),"--disposable-batch-replay",str(root),
            *map(str,[scope[k] for k in ("account","project","source")]),"0"*64],
            input="",encoding="utf-8",capture_output=True,timeout=60)
        assert wrong.returncode!=0 and "manifest changed" in wrong.stderr
        assert rows(root)==before and not list(root.glob(".fuul-batch-*"))
        keys,settings,ledger,provider_before=provider_fixture(root)
        env={**os.environ,"FULL_CYCLE_DATA_DIR":str(root)}
        if os.name!="nt":
            env["QT_QPA_PLATFORM"]="offscreen"
        result=subprocess.run([str(gui),"--backend",str(bridge),"--database",str(root/"projects.sqlite3"),
            "--translation-batch-executor",str(batch),"--translation-batch-test",str(output)],
            env=env,capture_output=True,timeout=300)
        assert result.returncode==0,(result.returncode,result.stdout[-8000:],result.stderr[-8000:])
        assert "PASS real Qt recorded batch" in (output/"result.txt").read_text(encoding="utf-8")
        after=rows(root)
        assert after[2]==before[2]
        for i in range(2):
            assert after[i]["translation_quality_status"]=="deterministic_accepted"
            assert after[i]["source_text"]==before[i]["source_text"]
            assert after[i]["publish_status"]==before[i]["publish_status"]
        journal=root/f".fuul-batch-{digest}"
        assert (journal/"1-saved.json").is_file() and (journal/"2-saved.json").is_file()
        assert path.read_bytes()==original
        assert provider_before==[settings.read_bytes(),ledger.read_bytes()]
        assert not (root/".fuul-translation-live-batch.json").exists()
        assert not list(root.glob(".fuul-live-*.json"))
        assert not any(key.encode() in result.stdout+result.stderr for key in keys)
        print("PASS Qt batch queue, protected selection, partial stop and verified resume")
    live_probe(gui,bridge,batch,output/"live-approval")


if __name__=="__main__":
    main()
