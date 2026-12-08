"""Print the lazy handler export map derived from handler modules.

This replaces the old self-modifying ``handlers/__init__.py`` helper.  It is a
maintenance aid only: application imports continue to use the explicit lazy map
stored in that package.
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HANDLERS = ROOT / "src" / "full_cycle_app" / "translation" / "gemini" / "api" / "handlers"


def discover_handlers() -> list[tuple[str, str]]:
    result: list[tuple[str, str]] = []
    for path in sorted(HANDLERS.glob("*.py")):
        if path.name == "__init__.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in tree.body:
            if isinstance(node, ast.ClassDef) and node.name.endswith("ApiHandler") and node.name != "BaseApiHandler":
                result.append((node.name, f".{path.stem}"))
    return result


def main() -> int:
    print("_HANDLER_IMPORTS = {")
    for class_name, module_name in discover_handlers():
        print(f'    "{class_name}": "{module_name}",')
    print("}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
