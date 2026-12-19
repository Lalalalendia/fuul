"""Real Qt job lifecycle with the accepted database translator and recorded transport."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from check_translation_events import prepare, verify_saved


def main():
    gui, bridge, translator, output = (Path(arg).resolve() for arg in sys.argv[1:])
    output.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="fuul-native-translation-gui-") as directory:
        root=Path(directory).resolve()
        _,before=prepare(root)
        env={**os.environ,"FULL_CYCLE_DATA_DIR":str(root)}
        if os.name!="nt":
            env["QT_QPA_PLATFORM"]="offscreen"
        result=subprocess.run([str(gui),"--backend",str(bridge),"--database",str(root/"projects.sqlite3"),
            "--translation-executor",str(translator),"--translation-job-test",str(output)],
            env=env,capture_output=True,timeout=240)
        diagnostic=output/"translation-failure.txt"
        assert result.returncode==0,(result.returncode,result.stdout[-8000:],result.stderr[-8000:],
            diagnostic.read_text(encoding="utf-8",errors="replace") if diagnostic.is_file() else "")
        assert "PASS real Qt controlled translation" in (output/"result.txt").read_text(encoding="utf-8")
        verify_saved(root,before)
        workspaces=list(root.glob(".fuul-translation-qt-*"))
        assert len(workspaces)==2 and all((p/"queue_snapshot.db").is_file() for p in workspaces)
        print("PASS Qt translation and independent SQLite readback")


if __name__=="__main__":
    main()
