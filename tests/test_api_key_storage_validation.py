from __future__ import annotations

from threading import RLock

from full_cycle_app.translation.gemini.utils.settings_store.keys import KeysOperations


KEY_A = "AIza" + "A" * 35
AUTH_A = "AQ." + "B" * 48


class _DummyKeysStore(KeysOperations):
    def __init__(self) -> None:
        self.file_lock = RLock()
        self._cache = {"api_keys_with_status": []}
        self.events = []

    def _publish_rpd_snapshot_unsafe(self) -> None:
        pass

    def _request_save(self) -> None:
        pass

    def _post_event(self, event: str, data=None) -> None:
        self.events.append((event, data))


def test_settings_store_refuses_garbage_even_when_called_without_ui() -> None:
    store = _DummyKeysStore()
    added = store.add_keys_atomically({KEY_A, "garbage", "AIzaShort"}, "gemini")

    assert added == 1
    assert [item["key"] for item in store._cache["api_keys_with_status"]] == [KEY_A]


def test_runtime_key_getter_filters_legacy_garbage_already_present_in_settings() -> None:
    store = _DummyKeysStore()
    store._cache["api_keys_with_status"] = [
        {"key": "old garbage", "provider": "gemini", "status_by_model": {}},
        {"key": KEY_A, "provider": "gemini", "status_by_model": {}},
    ]

    assert store.get_api_keys() == [KEY_A]


def test_settings_store_accepts_new_aq_authorization_key() -> None:
    store = _DummyKeysStore()
    assert store.add_keys_atomically({AUTH_A}, "gemini") == 1
    info = store.get_key_info(AUTH_A)
    assert info is not None
    assert info["auth_status"]["state"] == "unverified"
    assert store.get_api_keys() == [AUTH_A]


def test_provider_auth_rejection_is_persistent_but_not_quota_exhaustion() -> None:
    store = _DummyKeysStore()
    store.add_keys_atomically({AUTH_A}, "gemini")
    assert store.mark_key_auth_status(AUTH_A, "rejected", reason="ACCESS_TOKEN_TYPE_UNSUPPORTED", http_status=401)
    info = store.get_key_info(AUTH_A)
    assert info["auth_status"]["state"] == "rejected"
    assert info.get("status_by_model") == {}
    assert store.get_api_keys() == []
    assert store.clear_key_auth_status(AUTH_A)
    assert store.get_api_keys() == [AUTH_A]
