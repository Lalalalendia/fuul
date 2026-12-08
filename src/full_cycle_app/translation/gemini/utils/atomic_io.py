import json
import os
import tempfile
import threading
import time
_REPLACE_MAX_ATTEMPTS = 20
_REPLACE_MAX_DELAY_SECONDS = 0.05
_replace_lock = threading.Lock()
_native_replace = os.replace
def _is_transient_replace_error(exc: OSError) -> bool:
    # Определяет временную Windows-блокировку, при которой атомарную подмену можно безопасно повторить.
    error_text = str(exc).lower()
    errno_val = getattr(exc, 'errno', None)
    winerror_val = getattr(exc, 'winerror', None)
    return (
        'used by another process' in error_text
        or 'sharing violation' in error_text
        or 'permission denied' in error_text
        or 'access is denied' in error_text
        or errno_val in (13, 16, 32)
        or winerror_val in (5, 32, 33)
    )
def _replace_with_retry(src: str, dst: str) -> None:
    # Повторяет только временно заблокированный os.replace и всегда ограничивает общее число попыток.
    for attempt in range(_REPLACE_MAX_ATTEMPTS):
        try:
            _native_replace(src, dst)
            return
        except OSError as exc:
            if not _is_transient_replace_error(exc) or attempt == _REPLACE_MAX_ATTEMPTS - 1:
                raise
            time.sleep(min(0.005 * (attempt + 1), _REPLACE_MAX_DELAY_SECONDS))
def atomic_write_text(path: str, content: str, encoding: str = 'utf-8') -> None:
    # Атомарно заменяет обычный дисковый файл и сериализует конкурирующие replace внутри процесса.
    target_path = os.fspath(path)
    directory = os.path.dirname(os.path.abspath(target_path)) or '.'
    os.makedirs(directory, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(prefix=f'.{os.path.basename(target_path)}.', suffix='.tmp', dir=directory)
    try:
        with os.fdopen(fd, 'w', encoding=encoding, newline='') as f:
            fd = -1
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        with _replace_lock:
            _replace_with_retry(temp_path, target_path)
        temp_path = None
    finally:
        if fd != -1:
            os.close(fd)
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass
def atomic_write_json(path: str, data, *, ensure_ascii: bool = False, indent: int = 2, sort_keys: bool = False) -> None:
    # Сериализует JSON в памяти и атомарно заменяет целевой файл только после успешной сериализации.
    content = json.dumps(data, ensure_ascii=ensure_ascii, indent=indent, sort_keys=sort_keys)
    atomic_write_text(path, content, encoding='utf-8')