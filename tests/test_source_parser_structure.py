from pathlib import Path

from full_cycle_app.sources.parsers.constants import CONFIG_PATH


def test_source_parser_is_integrated_into_application_package() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    src_root = repo_root / "src"
    app_root = src_root / "full_cycle_app"

    assert (app_root / "sources" / "parsers" / "engine.py").is_file()
    assert (app_root / "sources" / "china" / "service.py").is_file()
    assert (app_root / "sources" / "china" / "worker.py").is_file()
    assert (app_root / "sources" / "china" / "repository.py").is_file()
    assert (app_root / "browser" / "profiles.py").is_file()
    assert (app_root / "common" / "utils.py").is_file()

    assert not (src_root / "l2_mod").exists()
    assert not (src_root / "blocks").exists()


def test_source_parser_config_path_points_to_packaged_resource() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    expected = repo_root / "src" / "full_cycle_app" / "resources" / "source_parser" / "config_lxml_parser.json"

    config_path = Path(CONFIG_PATH)

    assert config_path.exists()
    assert config_path.resolve() == expected.resolve()
