"""Full Erolate editor/receipt lifecycle, on a separate recorded-only profile."""
from contextlib import closing
import json
import sqlite3
import subprocess
import tempfile
from pathlib import Path


BODY = "<p>Recorded chapter text must remain unchanged.</p>"
MARKERS = {
    ".fuul-workspace-ready": b"FUUL local workspace v1\n",
    ".fuul-test-profile": b"disposable\n",
    ".fuul-managed-profile": b"managed-disposable\n",
}


def clone(source, target):
    target.mkdir()
    for name in ("projects.sqlite3", "erolate.sqlite3"):
        with closing(sqlite3.connect(source / name)) as db:
            with closing(sqlite3.connect(target / name)) as copy:
                db.backup(copy)
    for name, value in MARKERS.items():
        (target / name).write_bytes(value)


def command(program, args, request, env, ok=True):
    result = subprocess.run([str(program), *map(str, args)], env=env,
                            input=(json.dumps(request)+"\n").encode(),
                            capture_output=True, timeout=120)
    assert (result.returncode == 0) == ok, (request, result.stderr, result.stdout)
    if ok:
        value = json.loads(result.stdout)
        assert value["remote_requests"] == 0
        return value
    assert not result.stdout
    return None


def receipt(target, project, chapter, link):
    with closing(sqlite3.connect(target / "erolate.sqlite3")) as db:
        return db.execute(
            "SELECT status,action,html_hash,advertised_book_ids FROM erolate_ad_log "
            "WHERE link_id=? AND project_id=? AND rulate_chapter_id=?",
            (link, project, chapter)).fetchone()


def intent(target, project, chapter):
    with closing(sqlite3.connect(target / "erolate.sqlite3")) as db:
        table = db.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' "
                           "AND name='erolate_native_ad_intents'").fetchone()[0]
        if not table:
            return None
        row = db.execute("SELECT payload FROM erolate_native_ad_intents "
                         "WHERE project_id=? AND chapter_id=?",
                         (project, chapter)).fetchone()
        return json.loads(row[0]) if row else None


def exercise_recorded(publication, bridge, env, source, owner, link, project, ids, original):
    with tempfile.TemporaryDirectory(prefix="erolate-recorded-", dir=source.parent) as tmp:
        target = Path(tmp) / "fuul-native-workspace"
        clone(source, target)
        args = ["--erolate-recorded", target, owner, project]
        def preview(mode):
            return command(bridge, ["--workspace-erolate", target, owner],
                           {"action":"ad_preview","link":link,"mode":mode,
                            "projects":[project]}, env)

        plan = preview("last_free")
        assert plan == original
        task = plan["tasks"][0]
        chapter = ids[0]
        req = {"consent":"RUN_RECORDED_EROLATE_ONLY","scenario":"apply",
               "link":link,"chapter":chapter,"mode":"last_free","expected":plan["fingerprint"]}

        def run(payload, ok=True):
            result = command(publication, args, payload, env, ok)
            if ok:
                assert result["transport"] == "recorded" and not result["production_authority"]
            return result

        # No ordinary workspace may enter the recorded mutation route.
        run(req, False)
        assert receipt(target, project, chapter, link) is None
        (target / ".fuul-publication-lab").write_bytes(b"recorded-publication-only\n")
        run({**req,"consent":"wrong"},False)
        run({**req,"expected":"0"*64},False)

        wrong = run({**req,"scenario":"wrong_account"})
        assert wrong["status"] == "REVIEW_REQUIRED" and wrong["fixture_editor_calls"] == 0
        assert receipt(target, project, chapter, link) is None
        assert intent(target, project, chapter) is None

        # Real editor saves the notice but its response is lost. No done
        # receipt may be manufactured, and the same approval cannot be reused.
        lost = run({**req,"scenario":"lost_reply"})
        assert lost["status"] == "REVIEW_REQUIRED"
        assert lost["fixture_saves"] == 1 and lost["fixture_editor_calls"] > 1
        assert lost["fixture_notice"] == task["html"] and lost["fixture_body"] == BODY
        review = receipt(target, project, chapter, link)
        assert review == ("review","create",task["html_hash"],
                          json.dumps(task["advertised_book_ids"],separators=(",",":")))
        pending = intent(target, project, chapter)
        assert pending and pending["task"]["html_hash"] == task["html_hash"]
        assert len(pending["after"]) == 2
        assert preview("last_free")["skipped"][0]["reason"] == "RECONCILE_REQUIRED"
        run(req, False)

        recover = {"consent":"RUN_RECORDED_EROLATE_ONLY","scenario":"reconcile",
                   "link":link,"chapter":chapter,"initial_notice":lost["fixture_notice"]}
        mismatch = run({**recover,"scenario":"reconcile_changed_body"})
        assert mismatch["status"] == "REVIEW_REQUIRED"
        assert mismatch["fixture_editor_calls"] == mismatch["fixture_saves"] == 0
        assert receipt(target, project, chapter, link) == review
        assert intent(target, project, chapter) == pending

        verified = run(recover)
        assert verified["status"] == "VERIFIED" and verified["result"]["action"] == "create"
        assert verified["fixture_editor_calls"] == verified["fixture_saves"] == 0
        assert verified["fixture_body"] == BODY
        assert receipt(target, project, chapter, link)[:3] == ("done","create",task["html_hash"])
        assert intent(target, project, chapter) is None
        assert preview("last_free")["skipped"][0]["reason"] == "ALREADY_CURRENT"
        run(recover, False)

        # Revise a catalog title on the isolated copy. The former verified hash
        # authorizes exactly that old fragment, not a story containing its marker.
        with closing(sqlite3.connect(target / "erolate.sqlite3")) as db, db:
            db.execute("UPDATE erolate_books SET title=title||' revised' WHERE link_id=? AND book_id=?",
                       (link,task["erolate_book_id"]))
        revised = preview("last_free")
        new_task = revised["tasks"][0]
        assert new_task["html_hash"] != task["html_hash"]
        replace = {**req,"expected":revised["fingerprint"],"initial_notice":task["html"]}
        mixed = run({**replace,"initial_notice":"<p>Story must survive.</p>"+task["html"]})
        assert mixed["status"] == "REVIEW_REQUIRED" and mixed["fixture_editor_calls"] == 0
        assert receipt(target, project, chapter, link)[:3] == ("done","create",task["html_hash"])
        result = run(replace)
        assert result["status"] == "VERIFIED" and result["result"]["action"] == "replace"
        assert result["fixture_saves"] == 1 and result["fixture_body"] == BODY
        assert result["fixture_notice"] == new_task["html"]
        assert receipt(target, project, chapter, link)[:3] == ("done","replace",new_task["html_hash"])

        # A paid chapter is saved in the emulator but the story unexpectedly
        # changes. The executor must not mark the operation done.
        paid = preview("last_all")
        paid_task = paid["tasks"][0]
        assert paid_task["chapter_id"] == ids[1] and paid_task["is_paid"] == 1
        altered = run({**req,"chapter":ids[1],"mode":"last_all",
                       "expected":paid["fingerprint"],"scenario":"changed_body"})
        assert altered["status"] == "REVIEW_REQUIRED" and altered["fixture_saves"] == 1
        assert altered["fixture_notice"] == paid_task["html"] and altered["fixture_body"] != BODY
        assert receipt(target, project, ids[1], link)[0] == "review"
        assert intent(target, project, ids[1]) is not None
        assert preview("last_all")["skipped"][0]["reason"] == "RECONCILE_REQUIRED"

        # Independent main DB comparison: no chapter body/access flag changed.
        query = ("SELECT rulate_chapter_id,is_paid,is_delayed,chapter_html FROM rulate_chapters "
                 "WHERE project_id=? ORDER BY toc_order,rulate_chapter_id")
        with closing(sqlite3.connect(source / "projects.sqlite3")) as old:
            with closing(sqlite3.connect(target / "projects.sqlite3")) as actual:
                assert old.execute(query,(project,)).fetchall() == actual.execute(query,(project,)).fetchall()
        print("PASS Erolate recorded editor: committed intent before click, lost reply, read-only exact recovery, marker-safe replacement, altered story refusal")
