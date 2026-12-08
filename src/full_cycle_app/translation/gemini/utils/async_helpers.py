# full_cycle_app.translation.gemini/utils/async_helpers.py
# -*- coding: utf-8 -*-
import asyncio
import functools
import threading
from concurrent.futures import Future
from typing import Any
def _start_daemon_future(future: Future, func, *, thread_name: str, start_gate: threading.Semaphore | None = None) -> None:
    # Запускает Future в daemon-потоке и при необходимости ограничивает старт общим semaphore.
    def runner():
        # Выполняет callable только после получения execution slot и публикует terminal result в Future.
        if start_gate is not None:
            start_gate.acquire()
        try:
            if not future.set_running_or_notify_cancel():
                return
            try:
                result = func()
            except BaseException as exc:
                future.set_exception(exc)
            else:
                future.set_result(result)
        finally:
            if start_gate is not None:
                start_gate.release()
    threading.Thread(target=runner, name=thread_name, daemon=True).start()
class BoundedDaemonExecutor:
    def __init__(self, max_workers: int, thread_name_prefix: str = "DaemonWorker"):
        # Создает daemon executor с semaphore-лимитом, эквивалентным max_workers.
        if max_workers <= 0:
            raise ValueError("max_workers must be greater than 0")
        self._thread_name_prefix = thread_name_prefix
        self._lock = threading.Lock()
        self._slots = threading.Semaphore(max_workers)
        self._max_workers = max_workers
        self._futures = set()
        self._counter = 0
        self._shutdown = False
    def submit(self, func, *args, **kwargs) -> Future:
        # Создает cancellable Future, который начнет callable после получения свободного worker slot.
        with self._lock:
            if self._shutdown:
                raise RuntimeError("cannot schedule new futures after shutdown")
            self._counter += 1
            thread_name = f"{self._thread_name_prefix}-{self._counter}"
            future = Future()
            self._futures.add(future)
        def forget_finished(done_future):
            # Удаляет terminal Future из registry executor-а.
            with self._lock:
                self._futures.discard(done_future)
        future.add_done_callback(forget_finished)
        _start_daemon_future(
            future,
            functools.partial(func, *args, **kwargs),
            thread_name=thread_name,
            start_gate=self._slots,
        )
        return future
    def grow(self, max_workers: int) -> None:
        # Увеличивает live-capacity executor-а без остановки уже запущенных daemon workers.
        if max_workers <= 0:
            raise ValueError("max_workers must be greater than 0")
        with self._lock:
            if self._shutdown:
                raise RuntimeError("cannot resize executor after shutdown")
            if max_workers < self._max_workers:
                raise ValueError("BoundedDaemonExecutor supports grow-only resizing")
            extra_slots = max_workers - self._max_workers
            self._max_workers = max_workers
        for _ in range(extra_slots):
            self._slots.release()
    def shutdown(self, wait: bool = False, cancel_futures: bool = False) -> None:
        # Запрещает новые submit и не join-ит running daemon workers даже при wait=True.
        with self._lock:
            self._shutdown = True
            futures = list(self._futures)
        if cancel_futures:
            for future in futures:
                future.cancel()
def run_sync(func, *args, timeout: float = None, **kwargs) -> Any:
    # Делает sync callable awaitable через daemon-поток, чтобы cancel/timeout не удерживали завершение процесса.
    async def main_wrapper():
        # Запускает sync callable только при await и поддерживает обычную asyncio-отмену.
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            raise RuntimeError("run_sync() can only be awaited inside a running asyncio event loop.")
        future = Future()
        _start_daemon_future(
            future,
            functools.partial(func, *args, **kwargs),
            thread_name="RunSyncCall",
        )
        awaitable = asyncio.wrap_future(future, loop=loop)
        if timeout is None:
            return await awaitable
        return await asyncio.wait_for(awaitable, timeout=timeout)
    return main_wrapper()