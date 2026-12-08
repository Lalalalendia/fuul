from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Iterator


class ActivityRegistry:
    """Thread-safe process-local registry for long-running application activities."""

    def __init__(self) -> None:
        # Создаёт счётчики активности, чтобы параллельные операции одного типа не гасили друг друга.
        self._lock = threading.RLock()
        self._counts: dict[str, int] = {}

    def start(self, name: str) -> None:
        # Увеличивает счётчик выбранной долгой операции.
        key = str(name or "").strip().lower()
        if not key:
            raise ValueError("activity name is required")
        with self._lock:
            self._counts[key] = self._counts.get(key, 0) + 1

    def stop(self, name: str) -> None:
        # Уменьшает счётчик операции и удаляет нулевое состояние.
        key = str(name or "").strip().lower()
        if not key:
            return
        with self._lock:
            count = self._counts.get(key, 0)
            if count <= 1:
                self._counts.pop(key, None)
            else:
                self._counts[key] = count - 1

    def set_active(self, name: str, active: bool) -> None:
        # Синхронизирует boolean busy-сигнал с единичным registry-state без накопления повторных True.
        key = str(name or "").strip().lower()
        if not key:
            raise ValueError("activity name is required")
        with self._lock:
            if active:
                self._counts[key] = max(1, self._counts.get(key, 0))
            else:
                self._counts.pop(key, None)

    def is_active(self, name: str) -> bool:
        # Проверяет активность конкретной операции.
        key = str(name or "").strip().lower()
        with self._lock:
            return self._counts.get(key, 0) > 0

    def is_busy(self, *names: str) -> bool:
        # Проверяет любую активность либо только перечисленные типы операций.
        with self._lock:
            if not names:
                return any(count > 0 for count in self._counts.values())
            return any(self._counts.get(str(name or "").strip().lower(), 0) > 0 for name in names)

    def snapshot(self) -> dict[str, int]:
        # Возвращает immutable-по-смыслу снимок ненулевых activity counters для диагностики.
        with self._lock:
            return {name: count for name, count in self._counts.items() if count > 0}

    @contextmanager
    def track(self, name: str) -> Iterator[None]:
        # Оборачивает синхронную долгую операцию парой start/stop даже при исключении.
        self.start(name)
        try:
            yield
        finally:
            self.stop(name)


activity_registry = ActivityRegistry()
