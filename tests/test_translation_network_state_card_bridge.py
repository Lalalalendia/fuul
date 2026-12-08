from source_contracts import read_feature_source
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_project_card_exposes_translation_network_state_bridge():
    # Защищает bridge карточки проекта от потери при последующих full-file UI overlays.
    text = read_feature_source((ROOT / "src/full_cycle_app/projects/ui/dialogs.py"))
    assert "def set_translation_network_state(self, state: dict | None)" in text
    assert "self.translation_tasks.set_network_state(state)" in text


def test_main_window_network_state_delivery_has_backward_compatible_fallback():
    # Сетевое событие не должно ронять приложение даже со старой уже открытой карточкой.
    text = read_feature_source((ROOT / "src/full_cycle_app/ui/main_window/window.py"))
    assert 'setter = getattr(card, "set_translation_network_state", None)' in text
    assert 'elif hasattr(card, "translation_tasks")' in text
    assert "card.translation_tasks.set_network_state(snapshot)" in text
