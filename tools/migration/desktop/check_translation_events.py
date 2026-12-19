"""Real disposable executor: cancel before provider, cancel before commit, save."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
from queue import Queue
import sqlite3
import subprocess
import sys
import tempfile
import threading

from check_db_translation import seed


def prepare(root):
    source, before, described = seed(root)
    expected = json.loads((root / "expected.json").read_text(encoding="utf-8"))
    replay = {"chapter_index": 1, "source_hash": described["source_hash"],
              "xhtml_sha256": hashlib.sha256(described["xhtml"].encode()).hexdigest(),
              "segments": [{"covers":[f"{i:06}"],"translation":text} for i,text in enumerate(
                  ["Глава первая","Герой вошёл в комнату.","За окном наступил вечер."])]}
    (root / ".fuul-translation-replay.json").write_text(json.dumps(replay,ensure_ascii=False),encoding="utf-8")
    return expected, before


def rows(root):
    with closing(sqlite3.connect(root / "projects.sqlite3")) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute("SELECT * FROM source_chapters ORDER BY chapter_index")]


def invoke(binary, root, scope, stop_at=None):
    command=[str(binary),"--disposable-translation-events",str(root),
             *[str(scope[k]) for k in ("account","project","source")],"1"]
    proc=subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                          text=True,encoding="utf-8")
    queue=Queue(maxsize=8)

    def reader():
        for line in proc.stdout:
            queue.put(line)
        queue.put(None)

    thread=threading.Thread(target=reader,daemon=True)
    thread.start()
    events=[]
    try:
        for _ in range(4):
            line=queue.get(timeout=60)
            assert line is not None, "translator stopped without terminal receipt"
            event=json.loads(line)
            if event["event"]=="finished":
                assert proc.wait(timeout=15)==0
                assert event["worker_closed"] is True and event["production_authority"] is False
                return events,event
            boundary=(event["event"],event["done"])
            events.append(boundary)
            assert event["total"]==1
            proc.stdin.write("cancel\n" if boundary==stop_at else "continue\n")
            proc.stdin.flush()
        raise AssertionError("missing terminal receipt")
    finally:
        if not proc.stdin.closed:
            proc.stdin.close()
        if proc.poll() is None:
            try:
                proc.wait(timeout=60)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)
        errors=proc.stderr.read()
        if errors:
            print(errors[-8000:])
        proc.stdout.close()
        proc.stderr.close()
        thread.join(timeout=3)


def verify_saved(root, before):
    after=rows(root)
    assert after[1:]==before[1:]
    assert after[0]["translation_status"]=="translated"
    assert after[0]["translation_quality_status"]=="deterministic_accepted"
    assert "Герой вошёл в комнату." in after[0]["translated_text"]
    assert "За окном наступил вечер." in after[0]["translated_text"]
    for key in ("source_text","edited_source_text","normalized_source_text","publish_status","rulate_chapter_id"):
        assert after[0][key]==before[0][key]


def main():
    binary=Path(sys.argv[1]).resolve()
    with tempfile.TemporaryDirectory(prefix="fuul-native-translation-events-") as directory:
        root=Path(directory).resolve()
        scope,before=prepare(root)
        events,receipt=invoke(binary,root,scope,("translate",0))
        assert events==[("translate",0)] and receipt["status"]=="CANCELLED"
        assert rows(root)==before
        events,receipt=invoke(binary,root,scope,("commit",1))
        assert events==[("translate",0),("translate",1),("commit",1)]
        assert receipt["status"]=="CANCELLED" and rows(root)==before
        events,receipt=invoke(binary,root,scope)
        assert events==[("translate",0),("translate",1),("commit",1)]
        assert receipt["status"]=="DATABASE_SAVED" and receipt["revision_id"]>0
        verify_saved(root,before)
        workspaces=list(root.glob(".fuul-translation-qt-*"))
        assert len(workspaces)==3
        assert all((path/"queue_snapshot.db").is_file() for path in workspaces)
        print("PASS controlled database translation: two cancellations, durable queues and exact scoped save")


if __name__=="__main__":
    main()
