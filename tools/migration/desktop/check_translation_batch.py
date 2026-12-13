"""Offline batch acceptance on the real original schema; no HTTP."""
import hashlib
import json
from contextlib import closing
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile

from check_translation_events import prepare, rows


def fixtures(before):
    from full_cycle_app.translation.epub_bridge import describe_source_chapters
    described=describe_source_chapters(before)
    segments=[{"covers":[f"{i:06}"],"translation":text} for i,text in enumerate(
        ["Глава первая","Герой вошёл в комнату.","За окном наступил вечер."])]
    result=[]
    for row in before:
        chapter=row["chapter_index"]
        item=described[f"OEBPS/chapters/chapter_{chapter:06}.xhtml"]
        result.append({"chapter_index":chapter,"source_hash":item["source_hash"],
                       "xhtml_sha256":hashlib.sha256(item["xhtml"].encode()).hexdigest(),
                       "segments":segments})
    return result


def invoke(binary,root,scope,chapters,replies,ok=True,resume=False,workers=None):
    ids={k:scope[k] for k in ("account","project","source")}
    path=root/".fuul-translation-batch.json"
    manifest={**ids,"chapters":chapters}
    if workers is not None:
        manifest["workers"]=workers
    path.write_text(json.dumps(manifest,ensure_ascii=False),encoding="utf-8")
    mode="--disposable-batch-resume" if resume else "--disposable-batch-replay"
    cmd=[str(binary),mode,str(root),*map(str,ids.values())]
    result=subprocess.run(cmd,input=replies,encoding="utf-8",capture_output=True,timeout=120)
    assert (result.returncode==0)==ok,(result.returncode,result.stdout,result.stderr)
    events=[json.loads(line) for line in result.stdout.splitlines()]
    if not ok:
        assert not any(e["event"]=="chapter_saved" for e in events)
        return events
    terminal=events[-1]
    assert terminal["event"]=="finished" and terminal["worker_closed"] is True
    assert terminal["production_authority"] is False and terminal["provider_mode"]=="replay"
    assert terminal["done"]==len(terminal["saved"])
    return events


def parallel_check(binary):
    with tempfile.TemporaryDirectory(prefix="fuul-native-batch-parallel-") as directory:
        root=Path(directory).resolve()
        scope,before=prepare(root)
        chapters=fixtures(before)[:2]
        invoke(binary,root,scope,chapters,"",False,workers=9)
        assert rows(root)==before

        events=invoke(binary,root,scope,chapters,"continue\ncontinue\ncancel\n",workers=2)
        terminal=events[-1]
        assert terminal["status"]=="BATCH_CANCELLED" and terminal["done"]==1
        joined=[e for e in events if e["event"]=="wave_joined"]
        assert len(joined)==1 and joined[0]["workers_joined"]==2
        assert joined[0]["completed"]==2
        assert terminal["peak_leased_workers"]==2
        after=rows(root)
        assert after[1:]==before[1:]
        assert after[0]["translation_quality_status"]=="deterministic_accepted"
        ledgers=list(root.glob(".fuul-translation-batch-*/rpd.sqlite3"))
        assert len(ledgers)==1
        with closing(sqlite3.connect(ledgers[0])) as conn:
            assert conn.execute("SELECT COUNT(*),COUNT(DISTINCT key_hash) FROM request_ledger").fetchone()==(2,2)

        resumed=invoke(binary,root,scope,chapters,"continue\ncontinue\n",resume=True,workers=2)
        assert resumed[-1]["status"]=="BATCH_COMPLETED" and resumed[-1]["done"]==2
        assert [e["chapter_index"] for e in resumed if e["event"]=="chapter_saved"]==[2]
        final=rows(root)
        assert final[0]==after[0] and final[2]==before[2]
        assert final[1]["translation_quality_status"]=="deterministic_accepted"
        print("PASS concurrent recorded wave: two exclusive leases, one ordered DB writer, cancellation and resume")

    with tempfile.TemporaryDirectory(prefix="fuul-native-batch-parallel-held-") as directory:
        root=Path(directory).resolve()
        scope,before=prepare(root)
        chapters=fixtures(before)[:2]
        chapters[0]={**chapters[0],"segments":[]}
        events=invoke(binary,root,scope,chapters,"continue\n",workers=2)
        assert events[-1]["status"]=="BATCH_HELD" and events[-1]["done"]==0
        assert rows(root)==before
        assert [e["workers_joined"] for e in events if e["event"]=="wave_joined"]==[2]


def main():
    binary=Path(sys.argv[1]).resolve()
    with tempfile.TemporaryDirectory(prefix="fuul-native-batch-") as directory:
        root=Path(directory).resolve()
        scope,before=prepare(root)
        chapters=fixtures(before)
        invoke(binary,root,scope,[chapters[0],chapters[0]],"",False)
        invoke(binary,root,scope,chapters,"",False)  # protected third chapter, preflight all
        invoke(binary,root,scope,[chapters[0],{**chapters[1],"source_hash":"0"*64}],"",False)
        assert rows(root)==before

        events=invoke(binary,root,scope,chapters[:2],"continue\ncontinue\ncancel\n")
        terminal=events[-1]
        assert terminal["status"]=="BATCH_CANCELLED" and terminal["done"]==1
        assert [e["chapter_index"] for e in terminal["saved"]]==[1]
        after=rows(root)
        assert after[0]["translation_quality_status"]=="deterministic_accepted"
        assert after[1:]==before[1:]
        invoke(binary,root,scope,chapters[:2],"",False)  # never overwrite completed chapter
        assert rows(root)==after

        # Same immutable manifest resumes the verified committed prefix.
        evidence=list(root.glob(".fuul-batch-*/1-saved.json"))
        assert len(evidence)==1
        saved=evidence[0].read_bytes()
        evidence[0].unlink()
        invoke(binary,root,scope,chapters[:2],"",False,resume=True)
        assert rows(root)==after  # committed SQL without a receipt is held, never retried
        evidence[0].write_bytes(saved)
        record=json.loads(saved)
        record["database_revision"]="0"*64
        evidence[0].write_text(json.dumps(record),encoding="utf-8")
        invoke(binary,root,scope,chapters[:2],"",False,resume=True)
        assert rows(root)==after
        evidence[0].write_bytes(saved)
        invoke(binary,root,scope,[chapters[0],{**chapters[1],"source_hash":"0"*64}],
               "",False,resume=True)
        cancelled=invoke(binary,root,scope,chapters[:2],"continue\ncancel\n",resume=True)
        assert cancelled[-1]["status"]=="BATCH_CANCELLED" and rows(root)==after
        assert cancelled[-1]["done"]==1
        resumed=invoke(binary,root,scope,chapters[:2],"continue\ncontinue\n",resume=True)
        assert resumed[-1]["status"]=="BATCH_COMPLETED"
        assert [e["chapter_index"] for e in resumed[-1]["saved"]]==[1,2]
        assert [e["chapter_index"] for e in resumed if e["event"]=="chapter_saved"]==[2]
        final=rows(root)
        assert final[0]==after[0] and final[2]==before[2]
        assert final[1]["translation_quality_status"]=="deterministic_accepted"
        assert final[1]["translation_revision_id"]!=final[0]["translation_revision_id"]
        assert final[1]["source_text"]==before[1]["source_text"]
        assert final[1]["publish_status"]==before[1]["publish_status"]
        completed=invoke(binary,root,scope,chapters[:2],"",resume=True)
        assert completed[-1]["done"]==2 and rows(root)==final
        assert not any(e["event"]=="chapter_saved" for e in completed)
        print("PASS offline batch: verified prefix recovery, held missing receipt, immutable manifest, no overwrite")
    parallel_check(binary)


if __name__=="__main__":
    main()
