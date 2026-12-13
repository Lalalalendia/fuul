"""Compare real Qt lifecycle and N:M link edits with the frozen Python store."""
from contextlib import closing
import sqlite3

from full_cycle_app.storage.store import ProjectStore


def snapshot(path):
    with closing(sqlite3.connect(path)) as conn:
        conn.row_factory = sqlite3.Row
        return {
            "projects": [dict(row) for row in conn.execute("SELECT * FROM projects ORDER BY id")],
            "links": [list(row) for row in conn.execute(
                "SELECT project_id,project_source_id,source_chapter_index,rulate_chapter_id "
                "FROM source_rulate_links ORDER BY 1,2,3,4")],
        }


def compare(path, backup, before, project, source):
    assert snapshot(backup) == before
    oracle = ProjectStore(backup)
    try:
        oracle.set_project_lifecycle_status(project, "completed")
        oracle.add_source_rulate_links(project, source, [2, 4], [9000011, 9000012])
        oracle.remove_source_rulate_links(project, source, [9000011])
    finally:
        oracle.close()
    expected, actual = snapshot(backup), snapshot(path)
    for row, observed in zip(expected["projects"], actual["projects"]):
        if row["id"] == project:
            assert observed["lifecycle_status"] == "completed"
            row["updated_at"] = observed["updated_at"]
    assert expected == actual, "native local project controls differ from Python oracle"
    print("FUUL_PROJECT_CONTROLS actual Qt lifecycle and N:M anchors + Python parity PASS")


def rejected(account, project, source, other_account, other_source, read_only=False):
    state = {"op": "project_lifecycle", "account": account, "id": project, "source": 0,
             "expected": "active", "state": "archive"}
    link = {"op": "chapter_link", "account": account, "id": project, "source": source,
            "source_indexes": [2, 4], "rulate_ids": [9000011]}
    unlink = {**link, "op": "chapter_unlink"}
    if read_only:
        return [state, link, unlink]
    # The successful GUI transition has already changed active -> completed.
    return [
        state,
        {**state, "expected": "completed", "account": other_account},
        {**state, "expected": "completed", "state": "invalid"},
        {**link, "source": other_source},
        {**link, "source_indexes": [2, 999999]},
        {**link, "rulate_ids": [9000011, 999999]},
        {**unlink, "source": other_source},
    ]
