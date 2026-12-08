from source_contracts import read_feature_source
from pathlib import Path


MAIN_WINDOW = Path(__file__).resolve().parents[1] / "src" / "full_cycle_app" / "ui" / "main_window" / "window.py"


def test_source_and_publisher_controllers_are_lazy() -> None:
    # Защищает startup от создания source/publisher controller до первого профильного действия.
    source = read_feature_source(MAIN_WINDOW)
    init_body = source.split("def __init__(self):", 1)[1].split("def _source_controller", 1)[0]
    assert "self.__source_controller = None" in init_body
    assert "self.__publisher_controller = None" in init_body
    assert "SourceParserController(" not in init_body
    assert "PublisherController(" not in init_body
    assert "def _source_controller" in source
    assert "def _publisher_controller" in source
    assert "def _shutdown_source_controller" in source
    assert "def _shutdown_publisher_controller" in source
    assert "self._shutdown_source_controller()" in source
    assert "self._shutdown_publisher_controller()" in source


def test_statistics_windows_are_imported_on_demand() -> None:
    # Проверяет, что тяжёлые statistics windows больше не импортируются при загрузке main_window module.
    source = read_feature_source(MAIN_WINDOW)
    prefix = source.split("class MainWindow", 1)[0]
    assert "from full_cycle_app.statistics.ui.windows import" not in prefix
    assert "from full_cycle_app.statistics.ui.windows import StatisticsWindow" in source
    assert "from full_cycle_app.statistics.ui.windows import BookmarkPortfolioWindow" in source
    assert "from full_cycle_app.statistics.ui.windows import AdEffectivenessWindow" in source
