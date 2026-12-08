from __future__ import annotations

import threading
import time
import traceback
from collections import deque

_global_notifier = None


class PatientLock:
    """
    Справедливый строгий нерекурсивный замок с FIFO-очередью и диагностикой долгого владения.
    Watchdog никогда не передает владение сам: только настоящий owner может вызвать release().
    """

    _vip_threads = set()

    @classmethod
    def register_vip_thread(cls, thread_id):
        # Регистрирует поток с удвоенным порогом предупреждения о долгом владении.
        cls._vip_threads.add(thread_id)

    def __init__(self, timeout=30.0, global_timeout=20.0):
        # Создает строгий lock без аварийного захвата владения другим потоком.
        self._mutex = threading.RLock()
        self._cond = threading.Condition(self._mutex)
        self._owner = None
        self._waiters = deque()
        self._timeout = max(float(timeout), 0.01)
        self._global_timeout = max(float(global_timeout), 0.01)
        self._owner_ts = None
        self._owner_stack = None
        self._last_warning_owner = None
        self._last_warning_ts = 0.0

    def _take_ownership(self, thread_id):
        # Передает свободный lock только явно выбранному потоку.
        if self._owner is not None:
            return False
        self._owner = thread_id
        self._owner_ts = time.monotonic()
        self._owner_stack = traceback.format_stack()[:-2]
        self._last_warning_owner = None
        self._last_warning_ts = 0.0
        return True

    def _remove_waiter(self, thread_id):
        # Удаляет поток из очереди ожидания без изменения текущего owner.
        try:
            self._waiters.remove(thread_id)
        except ValueError:
            pass

    def _warn_about_stalled_owner(self, now):
        # Сообщает о долгом владении, не нарушая mutual exclusion.
        if self._owner is None or self._owner_ts is None:
            return
        owner_limit = self._timeout * (2.0 if self._owner in self._vip_threads else 1.0)
        if now - self._owner_ts <= owner_limit:
            return
        if self._last_warning_owner == self._owner and now - self._last_warning_ts < self._global_timeout:
            return
        culprit_stack = "".join(self._owner_stack) if self._owner_stack else "<Стек не сохранен>"
        print(
            f"\n[PatientLock WATCHDOG] Поток {self._owner} удерживает lock более {owner_limit:.1f} с. "
            "Владение НЕ передается другому потоку до настоящего release().\n"
        )
        global _global_notifier
        if _global_notifier:
            user_text = (
                f"ВНИМАНИЕ: Обнаружено долгое удержание замка!\n\n"
                f"Поток (ID {self._owner}) удерживает ресурс более {owner_limit:.1f} с.\n"
                f"Для сохранения целостности данных замок НЕ будет принудительно передан.\n\n"
                f"=== ИНФОРМАЦИЯ ДЛЯ ОТЛАДКИ ===\n{culprit_stack.strip()}"
            )
            _global_notifier.show_warning.emit("Long Lock Hold Detected", user_text)
        self._last_warning_owner = self._owner
        self._last_warning_ts = now

    def acquire(self, priority=False):
        # Захватывает lock строго после освобождения текущим owner и с учетом очереди.
        me = threading.get_ident()
        with self._cond:
            if self._owner == me:
                current_stack = "".join(traceback.format_stack()[:-1])
                original_stack = "".join(self._owner_stack) if self._owner_stack else "<Стек потерян>"
                error_report = (
                    f"\n{'!'*80}\n[PatientLock] CRITICAL RECURSION DETECTED\n"
                    f"Поток {me} пытается повторно захватить нерекурсивный lock.\n"
                    f"1. Первый захват:\n{original_stack}\n2. Повторный захват:\n{current_stack}\n{'!'*80}\n"
                )
                print(error_report)
                raise RuntimeError(error_report)
            if self._owner is None and not self._waiters:
                if self._take_ownership(me):
                    return
            if me not in self._waiters:
                if priority:
                    self._waiters.appendleft(me)
                else:
                    self._waiters.append(me)
            try:
                while True:
                    if self._owner is None and self._waiters and self._waiters[0] == me:
                        self._waiters.popleft()
                        if self._take_ownership(me):
                            return
                        self._waiters.appendleft(me)
                    self._warn_about_stalled_owner(time.monotonic())
                    self._cond.wait(timeout=0.5)
            except BaseException:
                self._remove_waiter(me)
                self._cond.notify_all()
                raise

    def acquire_priority(self):
        # Захватывает lock с постановкой текущего потока в начало очереди ожидания.
        self.acquire(priority=True)

    def release(self):
        # Освобождает lock только из потока, который действительно им владеет.
        me = threading.get_ident()
        with self._cond:
            if self._owner != me:
                raise RuntimeError(f"PatientLock release из не-владельца: owner={self._owner}, caller={me}")
            self._owner = None
            self._owner_ts = None
            self._owner_stack = None
            self._last_warning_owner = None
            self._last_warning_ts = 0.0
            self._cond.notify_all()

    def __enter__(self):
        # Захватывает lock для использования через with.
        self.acquire()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        # Освобождает lock при выходе из with-блока.
        self.release()


__all__ = ["PatientLock"]
