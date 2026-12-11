"""Same synthetic accounts and projects as gui_reference.py; no user data."""
import os
from pathlib import Path
import sys

path = Path(sys.argv[1]).resolve()
assert not path.exists(), "fixture must be new"
assert path.parent.name.startswith("fuul-native-"), "isolated temporary fixture required"
os.environ["FULL_CYCLE_DATA_DIR"] = str(path.parent)
from full_cycle_app.storage.store import ProjectStore

store = ProjectStore(path)
a = store.add_account(login="reference-a", site_user_id=900000001)
b = store.add_account(login="reference-b", site_user_id=900000002)
store.update_account_auth(a, success=True)
for book, title, lifecycle, owner, count in [
    (900001, "Эталон: активная книга", "active", a, 17),
    (900002, "Эталон: завершённая книга", "completed", a, 80),
    (900003, "Эталон: архивная книга", "archive", a, 0),
    (900004, "Эталон: второй аккаунт", "active", b, 5),
]:
    project = store.add_project(rulate_book_id=book, rulate_url=f"https://tl.rulate.ru/book/{book}",
                                title_ru=title, account_id=owner, rulate_chapter_count=count)
    store.set_project_lifecycle_status(project, lifecycle)
