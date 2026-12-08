from __future__ import annotations

import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
UI_FILE = ROOT / "src" / "full_cycle_app" / "accounts" / "ui" / "rulate.py"
ACTIONS_FILE = ROOT / "src" / "full_cycle_app" / "ui" / "main_window" / "accounts.py"


def _class_source(path: Path, class_name: str) -> str:
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            return ast.get_source_segment(source, node) or ""
    raise AssertionError(f"class {class_name} not found")


def test_add_rulate_account_dialog_does_not_use_direct_http() -> None:
    source = UI_FILE.read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported_roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported_roots.update(alias.name.split(".", 1)[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported_roots.add(node.module.split(".", 1)[0])

    assert not ({"urllib", "requests", "httpx", "aiohttp"} & imported_roots)
    dialog_source = _class_source(UI_FILE, "AddRulateAccountDialog")
    for forbidden in ("urlopen(", "requests.", "httpx.", "aiohttp.", "_fetch_profile_html"):
        assert forbidden not in dialog_source


def test_add_rulate_account_dialog_uses_local_login_and_then_chrome_auth() -> None:
    dialog_source = _class_source(UI_FILE, "AddRulateAccountDialog")
    assert "self.login_edit = QLineEdit()" in dialog_source
    assert "self.login_edit.text()" in dialog_source
    assert "extract_site_user_id_from_url(raw_url)" in dialog_source

    actions_source = _class_source(ACTIONS_FILE, "AccountsMainWindowActions")
    assert "self._project_store.add_account(" in actions_source
    assert "self._authorize_rulate_account(account_id)" in actions_source
