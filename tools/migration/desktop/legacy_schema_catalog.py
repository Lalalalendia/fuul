"""Verify the native additive migration catalog against the frozen Python source.

The runtime embeds static JSON and does not import Python, execute user SQL,
or require a Python installation. Run this tool after an intentional schema
contract change; CI compares every operation, not just object counts.
"""
import argparse
import ast
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[3]
SOURCE = ROOT / "src/full_cycle_app/storage"
TARGET = ROOT / "rust/crates/storage-core/src/legacy_schema/catalog.json"
NAMES = (
    "INITIAL_SCHEMA_SQL", "BOOK_LINKS_SCHEMA_SQL",
    "BOOK_SOURCE_LINKS_SCHEMA_SQL", "BOOK_FUNNEL_SCHEMA_SQL",
    "TRANSLATOR_SCHEMA_SQL", "BOOSTY_SCHEMA_SQL",
)
OBJECT = re.compile(
    r"CREATE\s+(?:UNIQUE\s+)?(TABLE|INDEX|TRIGGER)\s+IF\s+NOT\s+EXISTS\s+(\w+)\b",
    re.I,
)


def constants():
    tree = ast.parse((SOURCE / "schema_sql.py").read_text(encoding="utf-8"))
    return {
        node.targets[0].id: ast.literal_eval(node.value)
        for node in tree.body
        if isinstance(node, ast.Assign)
        and isinstance(node.targets[0], ast.Name)
    }


def objects(script):
    script = re.sub(r"^\s*PRAGMA\s+[^;]+;", "", script, flags=re.M | re.I)
    starts = [match.start() for match in re.finditer(r"^\s*" + OBJECT.pattern, script, re.M | re.I)]
    if not starts or script[:starts[0]].strip():
        raise ValueError("unexpected schema script")
    for start, end in zip(starts, starts[1:] + [len(script)]):
        sql = script[start:end].strip().removesuffix(";").strip()
        match = OBJECT.match(sql)
        if not match:
            raise ValueError(sql)
        yield {"kind": match[1].lower(), "name": match[2], "sql": sql + ";"}


def build():
    values = constants()
    tables, other, columns = [], [], []
    def add(obj):
        (tables if obj["kind"] == "table" else other).append(obj)

    for name in NAMES:
        for obj in objects(values[name]):
            add(obj)
    for operation in values["COMPATIBILITY_OPERATIONS"]:
        if operation[0] == "column":
            _, table, name, definition = operation
            columns.append({"table": table, "name": name, "definition": definition})
        else:
            assert operation[0] == "sql"
            for obj in objects(operation[1]):
                add(obj)
    tree = ast.parse((SOURCE / "schema.py").read_text(encoding="utf-8"))
    summaries = [
        node.value.strip() for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
        and "WITH bounds AS" in node.value
        and "INSERT INTO project_runtime_summary(" in node.value
        and "FROM projects p" in node.value
    ]
    assert len(summaries) == 1
    assert len({obj["name"] for obj in tables + other}) == len(tables + other)
    return {
        "tables": tables, "columns": columns, "objects": other,
        "edited_backfill": values["EDITED_TRANSLATION_BACKFILL_SQL"].strip(),
        "summary_backfill": summaries[0],
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    expected = build()
    if args.check:
        assert json.loads(TARGET.read_text(encoding="utf-8")) == expected, "native migration catalog drift"
        print(f"PASS frozen Python migration catalog: {len(expected['tables'])} tables, "
              f"{len(expected['columns'])} columns, {len(expected['objects'])} indexes/triggers")
    else:
        TARGET.write_text(json.dumps(expected, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
