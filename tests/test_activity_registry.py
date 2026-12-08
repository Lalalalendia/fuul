from full_cycle_app.common.activity import ActivityRegistry


def test_activity_registry_counts_parallel_operations() -> None:
    # Проверяет, что два параллельных владельца одного activity не гасят друг друга преждевременно.
    registry = ActivityRegistry()
    registry.start("translation")
    registry.start("translation")
    assert registry.is_active("translation") is True
    assert registry.snapshot()["translation"] == 2
    registry.stop("translation")
    assert registry.is_active("translation") is True
    registry.stop("translation")
    assert registry.is_busy() is False


def test_activity_registry_boolean_signal_is_idempotent() -> None:
    # Проверяет безопасную синхронизацию повторных Qt busy=True/False сигналов.
    registry = ActivityRegistry()
    registry.set_active("publish", True)
    registry.set_active("publish", True)
    assert registry.snapshot() == {"publish": 1}
    registry.set_active("publish", False)
    assert registry.snapshot() == {}
