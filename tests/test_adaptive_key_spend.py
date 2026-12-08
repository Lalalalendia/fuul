from __future__ import annotations

from full_cycle_app.translation.adaptive_spend import AdaptiveKeySpendPlanner, usable_gemini_keys


def test_adaptive_wave_grows_10_to_15_after_clean_wave():
    planner = AdaptiveKeySpendPlanner(list(range(1, 101)), initial_wave_size=10, max_wave_size=60, estimated_requests_per_chapter=1.0)
    first = planner.next_wave(remaining_requests=200)
    assert len(first) == 10
    stats = planner.record_wave(first, [], before_remaining_requests=200, after_remaining_requests=190)
    assert stats["next_wave_size"] == 15
    second = planner.next_wave(remaining_requests=190)
    assert len(second) == 15


def test_adaptive_wave_is_capped_by_remaining_request_budget():
    planner = AdaptiveKeySpendPlanner(list(range(1, 101)), initial_wave_size=20, max_wave_size=100, estimated_requests_per_chapter=2.0)
    # 10 requests * 90% / 2 req/chapter -> 4 chapters.
    wave = planner.next_wave(remaining_requests=10)
    assert len(wave) == 4


def test_adaptive_wave_learns_real_request_cost_and_shrinks_on_errors():
    planner = AdaptiveKeySpendPlanner(list(range(1, 51)), initial_wave_size=10, max_wave_size=60, estimated_requests_per_chapter=1.0)
    wave = planner.next_wave(remaining_requests=100)
    stats = planner.record_wave(wave, wave[4:], before_remaining_requests=100, after_remaining_requests=88)
    assert stats["succeeded"] == 4
    assert stats["missing"] == 6
    assert stats["requests_per_chapter"] > 1.0
    assert stats["next_wave_size"] == 6


def test_deferred_failures_are_retried_only_after_first_pass():
    planner = AdaptiveKeySpendPlanner([1, 2, 3], initial_wave_size=2, max_wave_size=10)
    first = planner.next_wave(None)
    assert first == [1, 2]
    planner.record_wave(first, [2], before_remaining_requests=None, after_remaining_requests=None)
    second = planner.next_wave(None)
    assert second == [3]
    planner.record_wave(second, [], before_remaining_requests=None, after_remaining_requests=None)
    retry = planner.next_wave(None)
    assert retry == [2]
    planner.record_wave(retry, [2], before_remaining_requests=None, after_remaining_requests=None)
    assert planner.next_wave(None) == []
    assert planner.remaining_count == 1


class _Settings:
    def load_key_statuses(self):
        return [
            {"key": "AIza" + "A" * 35, "provider": "gemini"},
            {"key": "AIza" + "B" * 35, "provider": "gemini"},
            {"key": "garbage", "provider": "gemini"},
        ]

    def is_key_limit_active(self, info, model_id):
        return info["key"].endswith("B" * 35)


def test_usable_gemini_keys_filters_invalid_and_exhausted(monkeypatch):
    # The model id is irrelevant to the stub's policy; keep this test independent of concrete model names.
    import full_cycle_app.translation.adaptive_spend as module

    monkeypatch.setattr(module.api_config, "all_models", lambda: {"Test": {"id": "model-id"}})
    assert usable_gemini_keys(_Settings(), "Test") == ["AIza" + "A" * 35]

class _AuthSettings:
    def load_key_statuses(self):
        return [
            {"key": "AQ." + "Q" * 48, "provider": "gemini", "auth_status": {"state": "unverified"}},
            {"key": "AQ." + "R" * 48, "provider": "gemini", "auth_status": {"state": "rejected"}},
        ]

    def is_key_limit_active(self, info, model_id):
        return False

    def is_key_auth_usable(self, info):
        return (info.get("auth_status") or {}).get("state") != "rejected"


def test_usable_gemini_keys_accepts_aq_and_skips_provider_rejected(monkeypatch):
    import full_cycle_app.translation.adaptive_spend as module

    monkeypatch.setattr(module.api_config, "all_models", lambda: {"Test": {"id": "model-id"}})
    assert usable_gemini_keys(_AuthSettings(), "Test") == ["AQ." + "Q" * 48]
