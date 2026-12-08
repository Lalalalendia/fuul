from __future__ import annotations

import ast
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
APP = SRC / "full_cycle_app"

FORBIDDEN_TOP_LEVEL_PACKAGES = {"blocks", "gemini_translator", "l2_mod", "config"}
FORBIDDEN_APP_PACKAGES = {"core", "checker", "publisher", "source_parser", "translator"}
FORBIDDEN_IMPORT_PREFIXES = (
    "blocks",
    "gemini_translator",
    "l2_mod",
    "full_cycle_app.core",
    "full_cycle_app.checker",
    "full_cycle_app.publisher",
    "full_cycle_app.source_parser",
    "full_cycle_app.translator",
)


def _module_name(path: Path) -> str:
    relative = path.relative_to(SRC).with_suffix("")
    parts = list(relative.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _module_exists(name: str) -> bool:
    path = SRC.joinpath(*name.split("."))
    return path.with_suffix(".py").is_file() or (path / "__init__.py").is_file()


def _top_level_internal_edges() -> dict[str, set[str]]:
    edges: dict[str, set[str]] = {}
    for path in APP.rglob("*.py"):
        module = _module_name(path)
        package = module.split(".") if path.name == "__init__.py" else module.split(".")[:-1]
        tree = ast.parse(path.read_text(encoding="utf-8"))
        targets: set[str] = set()
        for node in tree.body:
            if isinstance(node, ast.Import):
                targets.update(alias.name for alias in node.names if alias.name.startswith("full_cycle_app") and _module_exists(alias.name))
                continue
            if not isinstance(node, ast.ImportFrom):
                continue
            if node.level:
                base = package[: len(package) - (node.level - 1)]
                target = ".".join(base + ((node.module or "").split(".") if node.module else []))
            else:
                target = str(node.module or "")
            if target.startswith("full_cycle_app") and _module_exists(target):
                targets.add(target)
        edges[module] = targets
    return edges


def test_src_contains_one_application_package() -> None:
    package_dirs = {
        path.name
        for path in SRC.iterdir()
        if path.is_dir() and (path / "__init__.py").is_file()
    }
    assert package_dirs == {"full_cycle_app"}
    assert not any((SRC / name).exists() for name in FORBIDDEN_TOP_LEVEL_PACKAGES)


def test_historical_split_packages_are_gone() -> None:
    assert not any((APP / name).exists() for name in FORBIDDEN_APP_PACKAGES)
    assert not list(APP.rglob("*_parts"))
    assert not list(APP.rglob("repository_*.py"))
    assert not list(APP.rglob("dependencies.py"))
    assert not list(APP.rglob("controller_dependencies.py"))


def test_internal_imports_use_feature_namespaces_only() -> None:
    violations: list[str] = []
    for path in APP.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            for name in names:
                if any(name == prefix or name.startswith(prefix + ".") for prefix in FORBIDDEN_IMPORT_PREFIXES):
                    violations.append(f"{path.relative_to(ROOT)}:{node.lineno}: {name}")
    assert violations == []


def test_application_sources_do_not_use_donor_vocabulary() -> None:
    hits = []
    for path in APP.rglob("*.py"):
        if "donor" in path.read_text(encoding="utf-8").casefold():
            hits.append(path.relative_to(ROOT).as_posix())
    assert hits == []


def test_top_level_internal_import_graph_is_acyclic() -> None:
    edges = _top_level_internal_edges()
    state: dict[str, int] = {}
    stack: list[str] = []
    cycles: list[str] = []

    def visit(module: str) -> None:
        state[module] = 1
        stack.append(module)
        for dependency in edges.get(module, ()):
            if dependency not in edges:
                continue
            marker = state.get(dependency, 0)
            if marker == 0:
                visit(dependency)
            elif marker == 1:
                start = stack.index(dependency)
                cycles.append(" -> ".join(stack[start:] + [dependency]))
        stack.pop()
        state[module] = 2

    for module in edges:
        if state.get(module, 0) == 0:
            visit(module)
    assert cycles == []


def test_packaged_resources_and_entrypoint_follow_new_layout() -> None:
    assert (APP / "resources" / "source_parser" / "config_lxml_parser.json").is_file()
    translation_resources = APP / "resources" / "translation"
    for name in (
        "api_providers.json",
        "internal_prompts.json",
        "default_prompt.txt",
        "default_glossary_prompt.txt",
        "default_correction_prompt.txt",
        "default_untranslated_prompt.txt",
        "default_word_exceptions.txt",
    ):
        assert (translation_resources / name).is_file()
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'full-cycle-app = "full_cycle_app.app.main:main"' in pyproject
    assert '"resources/translation/*.txt"' in pyproject


def test_application_sources_do_not_use_wildcard_imports() -> None:
    violations: list[str] = []
    for path in APP.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and any(alias.name == "*" for alias in node.names):
                violations.append(f"{path.relative_to(ROOT)}:{node.lineno}")
    assert violations == []


def test_pyinstaller_spec_is_syntactically_valid_and_uses_current_resources() -> None:
    spec = (ROOT / "FullCycleApp.spec").read_text(encoding="utf-8")
    ast.parse(spec)
    assert "src/full_cycle_app/resources/source_parser" in spec
    assert "src/full_cycle_app/resources/translation" in spec
    assert (ROOT / "launcher.py").is_file()
