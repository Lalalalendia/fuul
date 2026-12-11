"""Static candidate inventory, not proof that each Python window was rendered."""
from __future__ import annotations

import ast
from pathlib import Path


def tail(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def inventory(source: Path):
    result = []
    for path in sorted(source.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
        for cls in (node for node in ast.walk(tree) if isinstance(node, ast.ClassDef)):
            bases = [tail(base) for base in cls.bases]
            calls = [
                node for node in ast.walk(cls) if isinstance(node, ast.Call)
                and tail(node.func) in {"setWindowTitle", "addTab", "QPushButton", "QCheckBox", "QDialogButtonBox", "setHorizontalHeaderLabels"}
            ]
            if not calls and not set(bases).intersection({"QDialog", "QWidget", "QMainWindow"}):
                continue
            result.append({
                "path": path.relative_to(source).as_posix(), "class": cls.name,
                "line": cls.lineno, "bases": bases, "status": "SOURCE_CANDIDATE",
                "literal_controls": [
                    {"call": tail(node.func), "line": node.lineno,
                     "arguments": [arg.value for arg in node.args if isinstance(arg, ast.Constant) and isinstance(arg.value, str)]}
                    for node in sorted(calls, key=lambda node: node.lineno)
                ],
            })
    return result
