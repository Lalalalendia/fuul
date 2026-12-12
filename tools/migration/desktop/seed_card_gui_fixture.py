"""Populate the same isolated project used by the Python card reference."""
from pathlib import Path
import sys
from full_cycle_app.storage.store import ProjectStore
from card_fixture import seed_card
from metrics_fixture import seed_metrics
from quality_fixture import seed_quality

db = Path(sys.argv[1]).resolve()
assert db.parent.name.startswith("fuul-native-") and db.is_file()
store = ProjectStore(db)
try:
    project = store.get_project_by_rulate_id(900001)
    assert project and not store.list_sources(int(project["id"]))
    source_ids = seed_card(store, int(project["id"]), 900001)
    seed_metrics(store, int(project["id"]))
    seed_quality(store, source_ids)
finally:
    store.close()
