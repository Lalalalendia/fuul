import importlib.util
from pathlib import Path


MODULE_PATH = Path(__file__).resolve().parents[1] / 'src' / 'full_cycle_app' / 'quality' / 'ui' / 'alignment_layout.py'
SPEC = importlib.util.spec_from_file_location('alignment_layout_for_test', MODULE_PATH)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(MODULE)
build_alignment_positions = MODULE.build_alignment_positions


def test_alignment_layout_keeps_target_column_compact():
    # Проверяет, что target cards идут подряд с минимальным фиксированным gap без искусственного растягивания.
    _source, target, _bottom = build_alignment_positions(
        [], [('t1', 34.0), ('t2', 50.0), ('t3', 34.0)], [], top_y=42.0, source_gap=3.0, target_gap=1.0,
    )
    assert target == {'t1': 42.0, 't2': 77.0, 't3': 128.0}


def test_alignment_layout_moves_source_toward_effective_target_without_reordering():
    # Проверяет автоматическое смещение source к target при сохранении порядка и запрете перекрытий.
    source, target, _bottom = build_alignment_positions(
        [('s1', 34.0), ('s2', 34.0), ('s3', 34.0)],
        [('t1', 34.0), ('t2', 90.0), ('t3', 34.0)],
        [('s1', 't1'), ('s2', 't2'), ('s3', 't3')],
        top_y=42.0, source_gap=3.0, target_gap=1.0,
    )
    assert source['s1'] == 42.0
    assert source['s2'] > source['s1']
    assert source['s3'] >= source['s2'] + 34.0 + 3.0
    assert target['t2'] == 77.0


def test_alignment_layout_centers_many_to_one_source_group_without_changing_ids():
    # Проверяет many-to-one layout: source остаются в исходной последовательности и лишь геометрически сходятся к shared target.
    source, _target, _bottom = build_alignment_positions(
        [('s1', 34.0), ('s2', 34.0)],
        [('t1', 100.0)],
        [('s1', 't1'), ('s2', 't1')],
        top_y=42.0, source_gap=3.0, target_gap=1.0,
    )
    assert list(source) == ['s1', 's2']
    assert source['s2'] >= source['s1'] + 37.0
