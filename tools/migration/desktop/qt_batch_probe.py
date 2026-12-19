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
        manifest,raw=retire_and_prepare_next(batch,root,scope,manifest,raw,before)
        recovery_probe(gui,bridge,batch,output,root,scope,before,manifest,raw,settings,ledger,env)



def retire_and_prepare_next(batch,root,scope,manifest,raw,before):
    ids=[scope[k] for k in ("account","project","source")]
    sha=hashlib.sha256(raw).hexdigest()
    active=root/".fuul-translation-live-batch.json"
    archived=root/f".fuul-closed-batch-{sha}.json"
    command=[str(batch),"--disposable-live-batch-retire",str(root),*map(str,ids),sha]

    def retire(ok):
        result=subprocess.run(command,input="",encoding="utf-8",capture_output=True,timeout=60)
        assert (result.returncode==0)==ok,(result.stdout,result.stderr)
        assert rows(root)==before
        if ok:
            receipt=json.loads(result.stdout.splitlines()[-1])
            assert receipt["status"]=="BATCH_RETIRED" and receipt["provider_starts"]==0
            assert receipt["done"]==0 and receipt["unstarted"]==len(manifest["chapters"])
            assert receipt["archived_sha256"]==sha and archived.read_bytes()==raw
            assert not active.exists()
        else:
            assert active.read_bytes()==raw

    # Synthetic unknown attempt: even a malformed fence must hold the active slot.
    fence=root/f".fuul-live-{ids[0]}-{ids[1]}-{ids[2]}-1.json"
    fence.write_text("{}",encoding="utf-8")
    retire(False)
    assert not archived.exists() and fence.is_file()
    fence.unlink()
    archived.write_bytes(b"foreign evidence")
    retire(False)
    assert archived.read_bytes()==b"foreign evidence"
    archived.unlink()
    retire(True)
    # Review a different prompt as a genuinely distinct next batch. It too
    # stops at the first acknowledgement, never at the network layer.
    proposed={"selection":{"model_id":manifest["model_id"],"chapters":[1,2],
              "selected_keys":manifest["selected_keys"],"max_workers":2},
              "stream":False,"temperature_override":0.2,
              "custom_prompt":"Translate the next approved batch into Russian."}
    draft_command=[str(batch),"--disposable-batch-draft-review",str(root),*map(str,ids)]
    result=subprocess.run(draft_command,input=json.dumps(proposed),encoding="utf-8",
                          capture_output=True,timeout=60,check=True)
    draft=json.loads(result.stdout)
    assert draft["status"]=="LOCAL_BATCH_DRAFT_REVIEW"
    new=json.loads(draft["draft_json"])
    new["consent"]="SEND_SELECTED_BATCH_TO_GEMINI_ONCE"
    new_raw=json.dumps(new,ensure_ascii=False,separators=(",",":")).encode()
    new_sha=hashlib.sha256(new_raw).hexdigest()
    assert new_sha!=sha
    active.write_bytes(new_raw)
    start=[str(batch),"--disposable-live-batch-events",str(root),*map(str,ids),new_sha]
    cancelled=subprocess.run(start,input="cancel\n",encoding="utf-8",capture_output=True,timeout=60,check=True)
    receipt=json.loads(cancelled.stdout.splitlines()[-1])
    assert receipt["status"]=="BATCH_CANCELLED" and receipt["done"]==0
    assert archived.read_bytes()==raw and rows(root)==before
    assert not list(root.glob(".fuul-live-*.json")) and not list(root.glob(".fuul-batch-*"))
    print("PASS retirement: unknown fence and archive collision held, distinct next approved batch cancelled before send")
    return new,new_raw


def stage_recovery(root,partial):
    repo=Path(__file__).resolve().parents[3]
    env={**os.environ,"FUUL_LIVE_RECOVERY_FIXTURE":str(root)}
    env.pop("FUUL_STAGE_PARTIAL",None)
    if partial:
        env["FUUL_STAGE_PARTIAL"]="1"
    subprocess.run(["cargo","+1.100.1","test","--manifest-path",str(repo/"rust/Cargo.toml"),
                    "--locked","--offline","-p","fuul-application-core","--lib",
                    "desktop_live_translation::tests::stage_recorded_recovery",
                    "--","--ignored","--exact","--nocapture"],env=env,check=True,timeout=420)


def stage_missing_response(batch,root,ids,sha,manifest):
    cmd=[str(batch),"--disposable-live-batch-repair-review",str(root),*map(str,ids),sha]
    result=subprocess.run(cmd,input="",encoding="utf-8",capture_output=True,timeout=60,check=True)
    review=json.loads(result.stdout.splitlines()[-1])
    assert review["status"]=="LOCAL_REPAIR_REVIEW" and review["done"]==1
    strict=review["plan"]["strict_missing"]
    assert strict["status"]=="REVIEW_READY" and review["provider_starts"]==0
    item,=strict["pack"]["items"]
    candidate={"debt_id":item["work_id"],"segments":[{"segment_id":"repair-one",
                "covers":item["payload"]["atom_ids"],"translation":"За окном наступил вечер."}]}
    record={"status":"HOLD_BEFORE_REPAIR_PROVIDER","review":sha,"chapter_index":2,
            "model_id":manifest["model_id"],"key_sha256":manifest["selected_keys"][0],
            "pack_sha256":strict["pack_sha256"],"coverage_sha256":strict["coverage_sha256"]}
    workspace=root/".fuul-translation-recovery-partial"
    (workspace/"repair_intent.json").write_text(json.dumps(record),encoding="utf-8")
    (workspace/"repair_response.json").write_text(json.dumps({"intent":record,"complete":True,
        "reply":{"pack_sha256":strict["pack_sha256"],"response":json.dumps(candidate,ensure_ascii=False)}}),
        encoding="utf-8")


def recovery_probe(gui,bridge,batch,output,root,scope,before,manifest,raw,settings,ledger,env):
    # Stage only recorded results, never a provider start. The actual UI performs both imports.
    settings.unlink()
    ledger.unlink()
    ids=[scope[k] for k in ("account","project","source")]
    sha=hashlib.sha256(raw).hexdigest()
    stage_recovery(root,False)
    journal=root/f".fuul-batch-{sha}"
    journal.mkdir()
    (journal/"manifest.json").write_text(json.dumps({"version":1,"scope":ids,
        "manifest_sha256":sha,"total":len(manifest["chapters"])}),encoding="utf-8")

    def exercise(label):
        dest=output/label
        dest.mkdir(parents=True,exist_ok=True)
        result=subprocess.run([str(gui),"--backend",str(bridge),"--database",str(root/"projects.sqlite3"),
            "--translation-batch-executor",str(batch),"--translation-batch-live-pilot",
            "--translation-batch-recovery-test",str(dest)],env=env,capture_output=True,timeout=240)
        assert result.returncode==0,(result.returncode,result.stdout[-8000:],result.stderr[-8000:])
        assert "PASS native local recovery" in (dest/"result.txt").read_text(encoding="utf-8")
        assert not settings.exists() and not ledger.exists()
        assert (root/".fuul-translation-live-batch.json").read_bytes()==raw

    exercise("recover-completed")
    first=rows(root)
    assert first[0]["translation_quality_status"]=="deterministic_accepted"
    assert first[1:]==before[1:] and (journal/"1-saved.json").is_file()
    stage_recovery(root,True)
    dest=output/"cancel-repair"
    dest.mkdir(parents=True,exist_ok=True)
    repair_env={**env,"FUUL_TEST_REPAIR_CANCEL":"1"}
    cancelled=subprocess.run([str(gui),"--backend",str(bridge),"--database",str(root/"projects.sqlite3"),
        "--translation-batch-executor",str(batch),"--translation-batch-live-pilot",
        "--translation-batch-recovery-test",str(dest)],env=repair_env,capture_output=True,timeout=240)
    assert cancelled.returncode==0,(cancelled.returncode,cancelled.stdout[-8000:],cancelled.stderr[-8000:])
    assert "PASS native repair approval and cancellation before send" in (dest/"result.txt").read_text(encoding="utf-8")
    workspace=root/".fuul-translation-recovery-partial"
    assert not (workspace/"repair_intent.json").exists() and not (workspace/"repair_response.json").exists()
    assert rows(root)==first and not settings.exists() and not ledger.exists()
    stage_missing_response(batch,root,ids,sha,manifest)
    checkpoint=root/".fuul-translation-recovery-partial"/"primary_coverage.db"
    retained=checkpoint.read_bytes()
    exercise("recover-repair")
    after=rows(root)
    assert after[0]==first[0] and after[2]==before[2]
    assert after[1]["translation_quality_status"]=="deterministic_accepted"
    assert "Герой вошёл в комнату." in after[1]["translated_text"]
    assert "За окном наступил вечер." in after[1]["translated_text"]
    assert (journal/"2-saved.json").is_file() and checkpoint.read_bytes()==retained
    for i in range(2):
        for field in ("source_text","edited_source_text","normalized_source_text","publish_status"):
            assert after[i][field]==before[i][field]
    active=root/".fuul-translation-live-batch.json"
    archived=root/f".fuul-closed-batch-{sha}.json"
    evidence={p:p.read_bytes() for p in journal.iterdir() if p.is_file()}
    evidence.update({p:p.read_bytes() for p in root.glob(".fuul-live-*.json")})
    receipt=subprocess.run([str(batch),"--disposable-live-batch-retire",str(root),*map(str,ids),sha],
        input="",encoding="utf-8",capture_output=True,timeout=60,check=True)
    retired=json.loads(receipt.stdout)
    assert retired["status"]=="BATCH_RETIRED" and retired["done"]==2 and retired["unstarted"]==0
    assert retired["provider_starts"]==0 and archived.read_bytes()==raw and not active.exists()
    assert all(p.read_bytes()==data for p,data in evidence.items())
    assert rows(root)==after and checkpoint.read_bytes()==retained
    print("PASS native recovery: completed prefix, strict missing review, credential-free repair import and retirement")


def main():
    if len(sys.argv) not in (5, 6) or (len(sys.argv) == 6 and sys.argv[5] != "--recorded-only"):
        raise SystemExit("expected GUI BRIDGE BATCH OUTPUT [--recorded-only]")
    gui, bridge, batch, output = (Path(arg).resolve() for arg in sys.argv[1:5])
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
    if len(sys.argv) == 5:
        live_probe(gui,bridge,batch,output/"live-approval")


if __name__=="__main__":
    main()
