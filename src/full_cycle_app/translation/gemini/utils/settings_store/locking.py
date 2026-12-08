from __future__ import annotations

import os
import threading
import time
from contextlib import contextmanager

_SETTINGS_PATH_LOCKS_GUARD = threading.Lock()
_SETTINGS_PATH_LOCKS = {}
def _settings_thread_lock(config_file):
    # Возвращает общий reentrant lock для всех SettingsManager instances одного settings path в текущем процессе.
    lock_key = os.path.normcase(os.path.abspath(config_file))
    with _SETTINGS_PATH_LOCKS_GUARD:
        lock = _SETTINGS_PATH_LOCKS.get(lock_key)
        if lock is None:
            lock = threading.RLock()
            _SETTINGS_PATH_LOCKS[lock_key] = lock
        return lock
@contextmanager
def _settings_process_lock(config_file):
    # Сериализует settings/RPD read-modify-write path-scoped thread lock и OS-level cross-process lock.
    thread_lock = _settings_thread_lock(config_file)
    with thread_lock:
        lock_path = f'{config_file}.lock'
        os.makedirs(os.path.dirname(lock_path) or '.', exist_ok=True)
        handle = open(lock_path, 'a+b')
        try:
            if os.name == 'nt':
                import msvcrt
                handle.seek(0, os.SEEK_END)
                if handle.tell() == 0:
                    handle.write(b'0')
                    handle.flush()
                handle.seek(0)
                while True:
                    try:
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        time.sleep(0.05)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            yield
        finally:
            try:
                if os.name == 'nt':
                    import msvcrt
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            finally:
                handle.close()
