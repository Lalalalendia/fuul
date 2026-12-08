from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Callable


class ManualChromeSessionBusyError(RuntimeError):
    pass


@dataclass
class ManualChromeLease:
    ttl_seconds: int = 15 * 60
    warning_seconds: int = 60
    _deadline: float = field(init=False, repr=False)
    _warning_emitted: bool = field(default=False, init=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def __post_init__(self) -> None:
        # Инициализирует deadline ручной Chrome-сессии с безопасными нижними границами.
        self.ttl_seconds = max(30, int(self.ttl_seconds or 15 * 60))
        self.warning_seconds = max(1, min(int(self.warning_seconds or 60), self.ttl_seconds))
        self._deadline = time.monotonic() + self.ttl_seconds

    def renew(self) -> None:
        # Возвращает полный TTL после явной ручной активности пользователя.
        with self._lock:
            self._deadline = time.monotonic() + self.ttl_seconds
            self._warning_emitted = False

    def extend(self, seconds: int | None = None) -> None:
        # Продлевает текущий deadline без перезапуска Chrome-профиля.
        extension = max(30, int(seconds or self.ttl_seconds))
        with self._lock:
            self._deadline = max(self._deadline, time.monotonic()) + extension
            self._warning_emitted = False

    def remaining_seconds(self) -> int:
        # Возвращает целое число секунд до автоматического закрытия ручной сессии.
        with self._lock:
            return max(0, int(self._deadline - time.monotonic()))

    def take_expiry_warning(self) -> int | None:
        # Возвращает оставшийся TTL один раз при входе в warning-window.
        with self._lock:
            remaining = max(0, int(self._deadline - time.monotonic()))
            if remaining <= 0 or remaining > self.warning_seconds or self._warning_emitted:
                return None
            self._warning_emitted = True
            return remaining


@dataclass(frozen=True)
class ManualChromeSession:
    account_id: int
    kind: str
    close_callback: Callable[[str], bool | None]
    closed_event: threading.Event
    token: object
    close_lock: threading.Lock


class ManualChromeSessionRegistry:
    _lock = threading.Lock()
    _sessions: dict[int, ManualChromeSession] = {}

    @classmethod
    def register(cls, account_id: int, kind: str, close_callback: Callable[[str], bool | None], closed_event: threading.Event) -> object:
        # Регистрирует единственную ручную Chrome-сессию аккаунта без перезаписи живого владельца.
        aid = int(account_id)
        if aid <= 0:
            raise ValueError(f"account_id must be > 0, got {account_id!r}")
        token = object()
        with cls._lock:
            current = cls._sessions.get(aid)
            if current is not None and not current.closed_event.is_set():
                raise ManualChromeSessionBusyError(
                    f"Ручная Chrome-сессия аккаунта уже активна: {current.kind or 'manual'}"
                )
            cls._sessions[aid] = ManualChromeSession(
                account_id=aid,
                kind=str(kind or "manual"),
                close_callback=close_callback,
                closed_event=closed_event,
                token=token,
                close_lock=threading.Lock(),
            )
        return token

    @classmethod
    def unregister(cls, account_id: int, token: object) -> None:
        # Удаляет регистрацию только того worker-а, которому принадлежит переданный token.
        aid = int(account_id)
        with cls._lock:
            current = cls._sessions.get(aid)
            if current is not None and current.token is token:
                cls._sessions.pop(aid, None)

    @classmethod
    def close_for_automation(cls, account_id: int, timeout_seconds: float = 12.0) -> bool:
        # Просит ручную сессию закрыться и ждёт завершения её Chrome cleanup перед automation.
        aid = int(account_id)
        with cls._lock:
            session = cls._sessions.get(aid)
        if session is None or session.closed_event.is_set():
            return True
        with session.close_lock:
            if session.closed_event.is_set():
                return True
            try:
                approved = session.close_callback("automation")
            except Exception:
                return False
            if approved is False:
                return False
            return bool(session.closed_event.wait(max(0.0, float(timeout_seconds))))

    @classmethod
    def active_kind(cls, account_id: int) -> str:
        # Возвращает тип живой ручной сессии аккаунта для понятного UI-сообщения.
        aid = int(account_id)
        with cls._lock:
            session = cls._sessions.get(aid)
            if session is None or session.closed_event.is_set():
                return ""
            return str(session.kind or "manual")

    @classmethod
    def clear_for_tests(cls) -> None:
        # Очищает process-local registry между изолированными unit-тестами.
        with cls._lock:
            cls._sessions.clear()
