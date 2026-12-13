"""Native Qt batch acceptance with recorded transport and independent SQLite readback."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from check_translation_events import prepare, rows
from check_translation_batch import fixtures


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
        print("PASS Qt batch queue, protected selection, partial stop and verified resume")


if __name__=="__main__":
    main()
