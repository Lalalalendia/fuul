from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
APP = SRC / "full_cycle_app"

FORBIDDEN_DIR_NAMES = {"main_window_parts", "statistics_parts", "statistics_windows_parts", "qc_parts", "parts"}
FORBIDDEN_FILE_NAMES = {"shared.py", "controller_shared.py", "os_patch.py"}
FORBIDDEN_PATCH_TARGETS = {
    "builtins.open",
    "sqlite3.connect",
    "zipfile.ZipFile.__init__",
    "QtWidgets.QMessageBox.critical",
    "os.exists",
    "os.listdir",
    "os.makedirs",
    "os.remove",
    "os.rename",
    "os.replace",
    "os.isdir",
    "os.isfile",
}
FORBIDDEN_IMPORT_PREFIXES = (
    "blocks", "gemini_translator", "l2_mod",
    "full_cycle_app.core", "full_cycle_app.checker", "full_cycle_app.publisher",
    "full_cycle_app.source_parser", "full_cycle_app.translator",
)


def module_name(path: Path) -> str:
    rel = path.relative_to(SRC).with_suffix("")
    parts = list(rel.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def module_exists(name: str) -> bool:
    p = SRC.joinpath(*name.split("."))
    return p.with_suffix(".py").is_file() or (p / "__init__.py").is_file()


def resolve_from(path: Path, node: ast.ImportFrom) -> str:
    module = module_name(path)
    package = module.split(".") if path.name == "__init__.py" else module.split(".")[:-1]
    if not node.level:
        return str(node.module or "")
    base = package[: len(package) - (node.level - 1)]
    if node.module:
        base.extend(node.module.split("."))
    return ".".join(base)


def attribute_name(node: ast.AST) -> str | None:
    parts: list[str] = []
    current = node
    while isinstance(current, ast.Attribute):
        parts.append(current.attr)
        current = current.value
    if isinstance(current, ast.Name):
        parts.append(current.id)
        return ".".join(reversed(parts))
    return None


def main() -> int:
    errors: list[str] = []
    py_files = sorted(APP.rglob("*.py"))
    modules = {module_name(p): p for p in py_files}
    edges: dict[str, set[str]] = {name: set() for name in modules}

    for path in py_files:
        rel = path.relative_to(ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
                if isinstance(node, ast.Assign):
                    targets = node.targets
                else:
                    targets = [node.target]
                for assignment_target in targets:
                    target_name = attribute_name(assignment_target)
                    if target_name in FORBIDDEN_PATCH_TARGETS:
                        errors.append(f"{rel}:{node.lineno}: forbidden global monkey patch {target_name}")

        for node in tree.body:
            if isinstance(node, ast.ImportFrom):
                if any(alias.name == "*" for alias in node.names):
                    errors.append(f"{rel}:{node.lineno}: wildcard import")
                target = resolve_from(path, node)
                if target.startswith("full_cycle_app") and target and not module_exists(target):
                    # A from-package import can legally address attributes/reexports; only flag relative paths.
                    if node.level:
                        errors.append(f"{rel}:{node.lineno}: unresolved relative module {target}")
                if target in modules:
                    edges[module_name(path)].add(target)
                if any(target == p or target.startswith(p + ".") for p in FORBIDDEN_IMPORT_PREFIXES):
                    errors.append(f"{rel}:{node.lineno}: forbidden import {target}")
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    target = alias.name
                    if target in modules:
                        edges[module_name(path)].add(target)
                    if any(target == p or target.startswith(p + ".") for p in FORBIDDEN_IMPORT_PREFIXES):
                        errors.append(f"{rel}:{node.lineno}: forbidden import {target}")

    for path in APP.rglob("*"):
        if path.is_dir() and path.name in FORBIDDEN_DIR_NAMES:
            errors.append(f"forbidden directory: {path.relative_to(ROOT).as_posix()}")
        if path.is_file() and path.name in FORBIDDEN_FILE_NAMES:
            errors.append(f"forbidden transitional file: {path.relative_to(ROOT).as_posix()}")

    state: dict[str, int] = {}
    stack: list[str] = []
    def visit(name: str) -> None:
        state[name] = 1
        stack.append(name)
        for dep in edges[name]:
            if state.get(dep, 0) == 0:
                visit(dep)
            elif state.get(dep) == 1:
                i = stack.index(dep)
                errors.append("cycle: " + " -> ".join(stack[i:] + [dep]))
        stack.pop()
        state[name] = 2
    for name in edges:
        if state.get(name, 0) == 0:
            visit(name)

    if errors:
        print("Architecture check failed:")
        for item in errors:
            print(" -", item)
        return 1
    print(f"Architecture OK: {len(py_files)} modules, no wildcard imports, unresolved relative imports, or cycles")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
