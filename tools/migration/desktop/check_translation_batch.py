"""Offline batch acceptance on the real original schema; no HTTP."""
import hashlib
import json
from pathlib import Path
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


def invoke(binary,root,scope,chapters,replies,ok=True):
    ids={k:scope[k] for k in ("account","project","source")}
    path=root/".fuul-translation-batch.json"
    path.write_text(json.dumps({**ids,"chapters":chapters},ensure_ascii=False),encoding="utf-8")
    cmd=[str(binary),"--disposable-batch-replay",str(root),*map(str,ids.values())]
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

        cancelled=invoke(binary,root,scope,chapters[1:2],"continue\ncancel\n")
        assert cancelled[-1]["status"]=="BATCH_CANCELLED" and rows(root)==after
        resumed=invoke(binary,root,scope,chapters[1:2],"continue\ncontinue\n")
        assert resumed[-1]["status"]=="BATCH_COMPLETED"
        assert [e["chapter_index"] for e in resumed[-1]["saved"]]==[2]
        final=rows(root)
        assert final[0]==after[0] and final[2]==before[2]
        assert final[1]["translation_quality_status"]=="deterministic_accepted"
        assert final[1]["translation_revision_id"]!=final[0]["translation_revision_id"]
        assert final[1]["source_text"]==before[1]["source_text"]
        assert final[1]["publish_status"]==before[1]["publish_status"]
        print("PASS offline batch: scoped preflight, sequential saves, cancellation, explicit remainder, no overwrite")


if __name__=="__main__":
    main()
