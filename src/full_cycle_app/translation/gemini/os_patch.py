# os_patch.py
# -*- coding: utf-8 -*-
"""
ARCHITECTURE NOTE: TRANSPARENT FILE SYSTEM PROXY (ROUTER PATTERN)
-----------------------------------------------------------------
Этот модуль реализует паттерн "Прозрачный Прокси" для системных вызовов ввода-вывода.
Он НЕ ломает стандартную библиотеку, а маршрутизирует вызовы на основе пути:
1. Пути с префиксом `mem://` -> Маршрутизируются в виртуальную FS в оперативной памяти (PyFilesystem2).
   Это обеспечивает Zero-Disk I/O для тяжелых операций (распаковка EPUB, чанкинг).
2. Обычные пути -> Маршрутизируются в нативные функции OS (через сохраненные оригиналы).
Это позволяет библиотекам (zipfile (отдельно модифицирован), lxml) работать с данными в RAM без изменения их кода,
просто принимая виртуальные пути.
"""
import os
import sys
import asyncio
import builtins
import threading
import traceback
import shutil
import uuid
import fs
import zipfile
import sqlite3
import time
from collections import deque
from fs import path as fs_path
from PyQt6 import QtWidgets, QtCore
from PyQt6.QtCore import QTimer
VIRTUAL_PREFIX = "mem://"
_original = {
    "open": builtins.open, "exists": os.path.exists, "listdir": os.listdir,
    "makedirs": os.makedirs, "remove": os.remove, "rename": os.rename,
    "replace": os.replace, "isdir": os.path.isdir, "isfile": os.path.isfile,
    "os_path": os.path,
    "sqlite3_connect": sqlite3.connect  # <--- ДОБАВИТЬ
}
# --- БЕЗОПАСНЫЙ GUI-НОТИФИКАТОР ---
class DeadlockNotifier(QtCore.QObject):
    """
    Мост для передачи сигнала о Deadlock из фонового потока в GUI.
    Должен быть инициализирован в главном потоке.
    """
    show_warning = QtCore.pyqtSignal(str, str)
    def __init__(self):
        super().__init__()
        self.show_warning.connect(self._on_show)
    def _on_show(self, title, text):
        # Этот слот выполнится в ГЛАВНОМ потоке
        try:
            # 1. Пытаемся разделить текст на "сообщение для людей" и "технический стек"
            # Разделитель, который мы использовали в acquire
            separator = "=== ИНФОРМАЦИЯ ДЛЯ ОТЛАДКИ"
            if separator in text:
                parts = text.split(separator, 1)
                human_text = parts[0].strip()
                # Возвращаем заголовок обратно
                technical_text = separator + parts[1]
            else:
                # Если разделителя нет, суем все в детали
                human_text = "Произошла блокировка ресурса. См. детали."
                technical_text = text
            # 2. Создаем и настраиваем окно
            msg = QtWidgets.QMessageBox()
            msg.setIcon(QtWidgets.QMessageBox.Icon.Warning)
            msg.setWindowTitle(title)
            msg.setText(human_text)
            # Это создает сворачиваемую область со скроллом!
            msg.setDetailedText(technical_text)
            # 3. Добавляем кнопки
            copy_btn = msg.addButton("Скопировать всё", QtWidgets.QMessageBox.ButtonRole.ActionRole)
            close_btn = msg.addButton("Закрыть", QtWidgets.QMessageBox.ButtonRole.RejectRole)
            msg.setDefaultButton(close_btn)
            # 4. Логика копирования
            def copy_action():
                QtWidgets.QApplication.clipboard().setText(text)
                copy_btn.setText("Скопировано!")
                copy_btn.setEnabled(False)
            copy_btn.clicked.connect(copy_action)
            # 5. Делаем окно "поверх всех", чтобы пользователь точно заметил проблему
            msg.setWindowFlags(msg.windowFlags() | QtCore.Qt.WindowType.WindowStaysOnTopHint)
            msg.exec()
        except Exception as e:
            # Фолбэк на консоль, если GUI сломался
            print(f"Не удалось показать окно DeadlockNotifier: {e}")
            print(f"Original message:\n{text}")
_global_notifier = None
_mem_source_signatures = {}
_mem_source_signatures_lock = threading.Lock()
# --- КОД ВСПОМОГАТЕЛЬНЫХ ФУНКЦИЙ ---
def _parse_path(path):
    if isinstance(path, str) and path.startswith(VIRTUAL_PREFIX):
        mem_fs = _get_or_create_mem_fs()
        internal_path = path[len(VIRTUAL_PREFIX):]
        if not internal_path.startswith('/'):
            internal_path = '/' + internal_path
        return True, mem_fs, internal_path
    return False, None, path
def _safe_memfs_cleanup():
    app = QtWidgets.QApplication.instance()
    if hasattr(app, 'mem_fs') and app.mem_fs:
        print("--- [OS_PATCH] Закрытие виртуальной файловой системы... ---")
        app.mem_fs.close()
def _get_or_create_mem_fs():
    app = QtWidgets.QApplication.instance()
    if not hasattr(app, 'mem_fs'):
        print("--- [OS_PATCH] Открытие виртуальной файловой системы... ---")
        app.mem_fs = fs.open_fs('mem://')
        import atexit
        atexit.register(_safe_memfs_cleanup)
    return app.mem_fs
class HybridPath:
    def __getattr__(self, name):
        # Маршрутизирует os.path-вызовы между native path API и реальной virtual FS без предположения о полном совпадении API fs.path.
        original_attr = getattr(_original["os_path"], name, None)
        if original_attr is not None and not callable(original_attr):
            return original_attr
        def wrapper(path, *args, **kwargs):
            # Выполняет один os.path-вызов с корректной семантикой для mem:// и native путей.
            is_virtual, mem_fs, internal_path = _parse_path(path)
            if is_virtual:
                if name in ('exists', 'isfile', 'isdir', 'getsize'):
                    return getattr(mem_fs, name)(internal_path)
                if name == 'normcase':
                    normalized = _original["os_path"].normcase(internal_path).replace('\\', '/')
                    return VIRTUAL_PREFIX + normalized.lstrip('/')
                func = getattr(fs_path, name, None)
                if not callable(func):
                    raise NotImplementedError(f"os.path.{name} не поддерживается для mem:// путей.")
                result = func(internal_path, *args, **kwargs)
                if name in ('join', 'normpath', 'abspath') and isinstance(result, str):
                    if result.startswith('/'):
                        result = result[1:]
                    return VIRTUAL_PREFIX + result
                return result
            func = getattr(_original["os_path"], name)
            if name == 'join':
                import re
                original_result = func(path, *args, **kwargs)
                normalized_path = original_result.replace('\\', '/')
                if normalized_path.startswith('//'):
                    return '//' + re.sub(r'/+', '/', normalized_path[2:])
                return re.sub(r'(?<!:)/+', '/', normalized_path)
            return func(path, *args, **kwargs)
        return wrapper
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
class PatientSQLiteConnection(sqlite3.Connection):
    def execute(self, *args, **kwargs):
        # Используем встроенный busy_timeout, но с циклом для подстраховки
        MAX_BUSY_WAIT_SECONDS = 15.0
        start_time = time.monotonic()
        while True:
            try:
                # Пытаемся выполнить операцию. 
                # busy_timeout, установленный при соединении, заставит SQLite
                # подождать, если база занята.
                return super().execute(*args, **kwargs)
            except sqlite3.OperationalError as e:
                error_text = str(e).lower()
                # Если, несмотря на busy_timeout, мы все равно получили ошибку
                # "locked" или "busy"...
                if "locked" in error_text or "busy" in error_text:
                    # ...проверяем, не вышли ли мы за общий лимит ожидания.
                    if time.monotonic() - start_time > MAX_BUSY_WAIT_SECONDS:
                        raise # Если вышли - пробрасываем ошибку
                    # Если не вышли - делаем короткую паузу и пытаемся снова.
                    # Это дает шанс другим потокам (особенно читателям) завершить работу.
                    time.sleep(0.05) 
                else:
                    # Если ошибка не связана с блокировкой - пробрасываем ее.
                    raise
    def executemany(self, *args, **kwargs):
        # Логика полностью аналогична execute
        MAX_BUSY_WAIT_SECONDS = 15.0
        start_time = time.monotonic()
        while True:
            try:
                return super().executemany(*args, **kwargs)
            except sqlite3.OperationalError as e:
                error_text = str(e).lower()
                if "locked" in error_text or "busy" in error_text:
                    if time.monotonic() - start_time > MAX_BUSY_WAIT_SECONDS:
                        raise
                    time.sleep(0.05)
                else:
                    raise
def _patched_open(file, mode='r', *args, **kwargs):
    is_virtual, mem_fs, internal_path = _parse_path(file)
    if is_virtual:
        try:
            if 'b' in mode: return mem_fs.openbin(internal_path, mode)
            encoding = kwargs.get('encoding', 'utf-8')
            return mem_fs.open(internal_path, mode, encoding=encoding)
        except fs.errors.ResourceNotFound:
             raise FileNotFoundError(f"No such file in memfs: '{file}'")
    # --- НАЧАЛО НОВОЙ ЛОГИКИ: "Терпеливое" открытие реальных файлов ---
    MAX_RETRIES = 5
    RETRY_DELAY_SECONDS = 0.25 # Начинаем с 0.25, потом растем
    last_exception = None
    for attempt in range(MAX_RETRIES):
        try:
            # Пытаемся открыть файл, используя оригинальную, непатченную функцию
            return _original["open"](file, mode, *args, **kwargs)
        except (IOError, PermissionError, OSError) as e:
            last_exception = e
            # Проверяем, не пытаемся ли мы открыть папку как файл (это фатально, ретраить бесполезно)
            if isinstance(e, PermissionError) and os.path.isdir(file):
                raise e
            # Анализ ошибки
            error_str = str(e).lower()
            # Список признаков временной блокировки
            # 13 = Permission Denied (часто бывает при блокировке антивирусом на запись)
            errno_val = getattr(e, 'errno', None)
            is_permission_denied = (errno_val == 13)
            is_locking_error = (
                "used by another process" in error_str 
                or "sharing violation" in error_str 
                or "lock" in error_str
                or is_permission_denied # <--- ВАЖНО: Добавляем общий PermissionDenied в список ретраев
            )
            # Если это последняя попытка, или ошибка не похожа на блокировку - сдаемся
            if attempt == MAX_RETRIES - 1:
                raise e
            if is_locking_error:
                wait_time = RETRY_DELAY_SECONDS * (attempt + 1)
                print(f"[OS_PATCH:open] Файл '{os.path.basename(str(file))}' недоступен (Errno: {errno_val}). Повтор {attempt + 1}/{MAX_RETRIES} через {wait_time}с...")
                time.sleep(wait_time)
                continue # Переходим к следующей попытке
            else:
                # Если ошибка какая-то экзотическая - пробрасываем сразу
                raise e
    # Этот код выполнится, только если цикл закончится без return (теоретически невозможно из-за raise)
    if last_exception:
        raise last_exception
def _patched_exists(path):
    is_virtual, mem_fs, internal_path = _parse_path(path)
    if is_virtual:
        return mem_fs.exists(internal_path)
    return _original["exists"](path)
def _patched_listdir(path):
    is_virtual, mem_fs, internal_path = _parse_path(path)
    return mem_fs.listdir(internal_path) if is_virtual else _original["listdir"](path)
def _patched_makedirs(path, *args, **kwargs):
    # Сохраняет os.makedirs(exist_ok=...) семантику для native и mem:// путей.
    is_virtual, mem_fs, internal_path = _parse_path(path)
    if not is_virtual:
        return _original["makedirs"](path, *args, **kwargs)
    if len(args) > 2:
        raise TypeError(f'makedirs() takes from 1 to 3 positional arguments but {len(args) + 1} were given')
    positional_exist_ok = args[1] if len(args) > 1 else False
    exist_ok = bool(kwargs.pop('exist_ok', positional_exist_ok))
    kwargs.pop('mode', None)
    if kwargs:
        unexpected = next(iter(kwargs))
        raise TypeError(f"makedirs() got an unexpected keyword argument '{unexpected}'")
    return mem_fs.makedirs(internal_path, recreate=exist_ok)
def _patched_remove(path):
    is_virtual, mem_fs, internal_path = _parse_path(path)
    if is_virtual:
        return mem_fs.remove(internal_path)
    # --- ТЕРПЕЛИВОЕ УДАЛЕНИЕ ---
    MAX_RETRIES = 5
    for attempt in range(MAX_RETRIES):
        try:
            return _original["remove"](path)
        except (OSError, PermissionError) as e:
            if attempt == MAX_RETRIES - 1: raise e
            time.sleep(0.2 * (attempt + 1))
def _patched_isdir(path):
    is_virtual, mem_fs, internal_path = _parse_path(path)
    return mem_fs.isdir(internal_path) if is_virtual else _original["isdir"](path)
def _patched_isfile(path):
    is_virtual, mem_fs, internal_path = _parse_path(path)
    return mem_fs.isfile(internal_path) if is_virtual else _original["isfile"](path)
def _patched_rename(src, dst):
    # Выполняет rename без потери данных и сохраняет native no-op для одинаковых virtual путей.
    src_is_virtual, _, src_internal = _parse_path(src)
    dst_is_virtual, _, dst_internal = _parse_path(dst)
    if src_is_virtual and dst_is_virtual:
        if src_internal == dst_internal:
            return None
        if _patched_exists(dst):
            raise FileExistsError(f"Destination path '{dst}' already exists")
        return _get_or_create_mem_fs().move(src_internal, dst_internal)
    elif not src_is_virtual and not dst_is_virtual:
        # --- ТЕРПЕЛИВОЕ ПЕРЕИМЕНОВАНИЕ (NATIVE) ---
        MAX_RETRIES = 7 # Для переименования даем чуть больше попыток
        for attempt in range(MAX_RETRIES):
            try:
                return _original["rename"](src, dst)
            except (OSError, PermissionError) as e:
                # Если ошибка WinError 32 (занято) или 13 (доступ запрещен)
                error_str = str(e).lower()
                if "used by another process" in error_str or "sharing violation" in error_str or e.errno in (13, 32):
                    if attempt == MAX_RETRIES - 1: raise e
                    wait_time = 0.25 * (attempt + 1)
                    print(f"[OS_PATCH:rename] Файл занят, повтор {attempt+1}/{MAX_RETRIES} через {wait_time}с...")
                    time.sleep(wait_time)
                else:
                    raise e
    else:
        # Смешанный режим (Move между RAM и Disk)
        try:
            with _patched_open(src, 'rb') as f_src, _patched_open(dst, 'wb') as f_dst:
                shutil.copyfileobj(f_src, f_dst)
            _patched_remove(src)
        except Exception as e:
            raise OSError(f"Failed to move '{src}' to '{dst}': {e}") from e
def _patched_replace(src, dst):
    # Сохраняет replace-семантику без pre-delete и ретраит только временные Windows-блокировки.
    src_is_virtual, _, src_internal = _parse_path(src)
    dst_is_virtual, _, dst_internal = _parse_path(dst)
    if not src_is_virtual and not dst_is_virtual:
        max_retries = 7
        for attempt in range(max_retries):
            try:
                return _original["replace"](src, dst)
            except (OSError, PermissionError) as e:
                error_text = str(e).lower()
                errno_val = getattr(e, 'errno', None)
                winerror_val = getattr(e, 'winerror', None)
                is_locking_error = (
                    "used by another process" in error_text
                    or "sharing violation" in error_text
                    or "permission denied" in error_text
                    or errno_val in (13, 16, 32)
                    or winerror_val in (5, 32, 33)
                )
                if not is_locking_error or attempt == max_retries - 1:
                    raise
                wait_time = 0.25 * (attempt + 1)
                print(f"[OS_PATCH:replace] Файл занят, повтор {attempt+1}/{max_retries} через {wait_time}с...")
                time.sleep(wait_time)
    if src_is_virtual and dst_is_virtual:
        if src_internal == dst_internal:
            return None
        mem_fs = _get_or_create_mem_fs()
        return mem_fs.move(src_internal, dst_internal, overwrite=True)
    return _patched_rename(src, dst)
def _install_qt_message_handler():
    """
    Устанавливает продвинутый перехватчик сообщений Qt.
    Ловит: таймеры, смену Parent, проблемы потоков и QObject.
    """
    from PyQt6.QtCore import qInstallMessageHandler, QtMsgType
    import traceback
    import sys
    def qt_message_handler(mode, context, message):
        # 1. Определяем тип сообщения
        modes = {
            QtMsgType.QtDebugMsg: "Debug",
            QtMsgType.QtInfoMsg: "Info",
            QtMsgType.QtWarningMsg: "Warning",
            QtMsgType.QtCriticalMsg: "Critical",
            QtMsgType.QtFatalMsg: "Fatal"
        }
        mode_str = modes.get(mode, "Unknown")
        # Печатаем стандартное сообщение в stderr, чтобы оно не терялось
        print(f"[Qt {mode_str}] {message}", file=sys.stderr)
        # 2. Проверяем, является ли это ошибкой многопоточности
        msg_lower = message.lower()
        is_threading_error = (
            "thread" in msg_lower and 
            any(word in msg_lower for word in ["timer", "parent", "qobject"])
        )
        if is_threading_error:
            # Получаем текущий стек вызовов для анализа
            stack = traceback.extract_stack()
            stack_names = [frame.name for frame in stack]
            # Исправленный "странный момент": корректная проверка на зацикливание
            if "_patched_qmessagebox_critical" in stack_names:
                return
            # 3. Красивый вывод отчета
            print("\n" + "!"*80, file=sys.stderr)
            print(f"🕵️ [SHERLOCK] ОБНАРУЖЕНА ОШИБКА ПОТОКОВ!", file=sys.stderr)
            print(f"   Тип: {mode_str}", file=sys.stderr)
            print(f"   Сообщение Qt: {message}", file=sys.stderr)
            print("-" * 80, file=sys.stderr)
            print("   ПУТЬ В ПРИЛОЖЕНИИ (Traceback):", file=sys.stderr)
            # Печатаем стек, исключая сам обработчик для чистоты
            traceback.print_stack(limit=15) 
            print("!"*80 + "\n", file=sys.stderr)
    # Устанавливаем обработчик
    qInstallMessageHandler(qt_message_handler)
def _patched_zipfile_init(self, *args, **kwargs):
    # Делает ZipFile владельцем handle, который os_patch сам открыл для строкового пути.
    file_path = args[0] if args else kwargs.get('file')
    if not isinstance(file_path, str):
        return _original['zipfile_init'](self, *args, **kwargs)
    mode = args[1] if len(args) > 1 else kwargs.get('mode', 'r')
    if mode == 'a':
        binary_mode = 'r+b' if _patched_exists(file_path) else 'w+b'
    else:
        binary_mode = mode.replace('b', '') + 'b'
    file_obj = _patched_open(file_path, binary_mode)
    try:
        if args:
            result = _original['zipfile_init'](self, file_obj, *args[1:], **kwargs)
        else:
            patched_kwargs = dict(kwargs)
            patched_kwargs['file'] = file_obj
            result = _original['zipfile_init'](self, **patched_kwargs)
        self._filePassed = 0
        return result
    except BaseException:
        file_obj.close()
        raise
def _patched_sqlite3_connect(*args, **kwargs):
    # Создает shared-memory SQLite connection с retry-классом и явным busy timeout.
    """
    Обертка для sqlite3.connect, которая подменяет создаваемый класс
    на наш 'PatientSQLiteConnection' для общей in-memory базы.
    Shared in-memory SQLite работает с journal_mode=memory, а не WAL.
    """
    db_name_or_uri = args[0] if args else kwargs.get("database", "")
    is_our_shared_db = isinstance(db_name_or_uri, str) and "mode=memory" in db_name_or_uri and "cache=shared" in db_name_or_uri
    if is_our_shared_db:
        kwargs['factory'] = PatientSQLiteConnection
    conn = _original["sqlite3_connect"](*args, **kwargs)
    if is_our_shared_db:
        try:
            conn.execute("PRAGMA foreign_keys = ON;")
            conn.execute("PRAGMA busy_timeout = 15000;")
        except sqlite3.OperationalError:
            pass
    return conn
def copy_to_mem(real_path: str) -> str | None:
    # Кэширует real file в mem:// и перечитывает его только при изменении size/mtime_ns исходника.
    if not real_path or not _patched_exists(real_path):
        return None
    try:
        source_stat = os.stat(real_path)
        source_signature = (source_stat.st_size, source_stat.st_mtime_ns)
    except OSError as e:
        print(f"[OS_PATCH ERROR] Не удалось получить signature {real_path}: {e}")
        return None
    mem_fs = _get_or_create_mem_fs()
    normalized_path = _original["os_path"].abspath(real_path).replace(":", "_drive").replace("\\", "/")
    if normalized_path.startswith('/'):
        normalized_path = normalized_path[1:]
    virtual_path_internal_for_pyfs = "/" + normalized_path
    virtual_path_for_return = VIRTUAL_PREFIX + normalized_path
    with _mem_source_signatures_lock:
        cached_signature = _mem_source_signatures.get(virtual_path_for_return)
    if mem_fs.exists(virtual_path_internal_for_pyfs) and cached_signature == source_signature:
        return virtual_path_for_return
    try:
        mem_fs.makedirs(_original["os_path"].dirname(virtual_path_internal_for_pyfs), recreate=True)
        with _patched_open(real_path, 'rb') as f_real:
            mem_fs.writebytes(virtual_path_internal_for_pyfs, f_real.read())
    except Exception as e:
        print(f"[OS_PATCH ERROR] Не удалось скопировать {real_path} в memfs: {e}")
        return None
    with _mem_source_signatures_lock:
        _mem_source_signatures[virtual_path_for_return] = source_signature
    return virtual_path_for_return
def write_bytes_to_mem(data: bytes, extension: str = ".bin") -> str | None:
    mem_fs = _get_or_create_mem_fs()
    unique_name = f"/{uuid.uuid4().hex}{extension}"
    try:
        mem_fs.writebytes(unique_name, data)
        return VIRTUAL_PREFIX + unique_name
    except Exception as e:
        print(f"[OS_PATCH ERROR] Не удалось записать байты в memfs: {e}")
        return None
def copy_from_mem(virtual_path: str, real_path_dest: str) -> bool:
    # Публикует virtual file на диск old-or-new через temp + atomic replace без прямого truncation target.
    if not isinstance(virtual_path, str) or not virtual_path.startswith(VIRTUAL_PREFIX):
        return False
    mem_fs = _get_or_create_mem_fs()
    virtual_path_internal = virtual_path[len(VIRTUAL_PREFIX):]
    if not mem_fs.exists(virtual_path_internal):
        return False
    real_dest_dir = _original["os_path"].dirname(real_path_dest)
    temp_path = f"{real_path_dest}.{uuid.uuid4().hex}.tmp"
    try:
        if real_dest_dir:
            _original["makedirs"](real_dest_dir, exist_ok=True)
        with mem_fs.openbin(virtual_path_internal) as f_src:
            with _original["open"](temp_path, 'wb') as f_dst:
                shutil.copyfileobj(f_src, f_dst)
                f_dst.flush()
                os.fsync(f_dst.fileno())
        _patched_replace(temp_path, real_path_dest)
        return True
    except Exception as e:
        print(f"[OS_PATCH ERROR] Не удалось скопировать {virtual_path} в {real_path_dest}: {e}")
        return False
    finally:
        if _original["exists"](temp_path):
            try:
                _original["remove"](temp_path)
            except OSError:
                pass
_console_io_lock = threading.Lock()
def _force_console_and_print(title, text):
    """
    АВАРИЙНЫЙ МЕТОД: Открывает консоль и блокирует поток до вмешательства пользователя.
    Использует Lock, чтобы предотвратить скроллинг текста при лавине ошибок.
    """
    import sys
    import ctypes
    # Пытаемся захватить управление консолью.
    # Если консоль уже занята другой ошибкой, этот поток "уснет" здесь и будет ждать своей очереди.
    with _console_io_lock:
        # 1. Дублируем в stderr (для IDE)
        try:
            print(f"\n[CRITICAL FALLBACK] {title}\n{text}", file=sys.stderr)
        except:
            pass
        if sys.platform == "win32":
            try:
                kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
                # Создаем консоль только если её нет
                if kernel32.GetConsoleWindow() == 0:
                    kernel32.AllocConsole()
                    sys.stdout = open("CONOUT$", "w", encoding="utf-8")
                    sys.stderr = open("CONOUT$", "w", encoding="utf-8")
                    sys.stdin = open("CONIN$", "r", encoding="utf-8")
                # Звуковой сигнал
                ctypes.windll.user32.MessageBeep(0xFFFFFFFF)
                print("\n" + "!"*80)
                print(f"🛑 CRITICAL ERROR (THREAD LOCKED): {title}")
                print("-" * 80)
                print(text)
                print("!"*80)
                print("\n" + "="*40)
                print(">>> АВТОМАТИЧЕСКАЯ ПАУЗА <<<")
                print("Вывод заблокирован. Другие потоки ожидают очереди.")
                print("Вы можете спокойно прочитать текст выше.")
                print("Нажмите [ENTER], чтобы пропустить эту ошибку и показать следующую (если есть).")
                print("Или закройте окно, чтобы убить программу.")
                print("="*40 + "\n")
                try:
                    # Это и есть наша "автоматическая пауза".
                    # Пока вы не нажмете Enter, Lock не освободится, 
                    # и другие потоки не смогут написать ни строчки.
                    input("Нажмите Enter для продолжения... ")
                except Exception:
                    import time
                    while True: time.sleep(1)
            except Exception as e:
                # Если создание консоли упало, пишем файл
                try:
                    import os
                    desktop = os.path.join(os.path.join(os.environ['USERPROFILE']), 'Desktop')
                    with open(os.path.join(desktop, "CRITICAL_ERROR_LOG.txt"), "a", encoding="utf-8") as f:
                        f.write(f"\n\n{title}\n{text}\nConsole failed: {e}")
                except:
                    pass
def _patched_qmessagebox_critical(parent, title, text):
    """
    Критическое окно с защитой от 'Error Storm' (шторм ошибок) и зависания GUI.
    """
    # Инициализируем статический счетчик, если его нет
    if not hasattr(_patched_qmessagebox_critical, "active_count"):
        _patched_qmessagebox_critical.active_count = 0
    # --- ЗАЩИТА ОТ КАСКАДА ОШИБОК ---
    # Если одно окно уже открыто, не пытаемся открыть второе (оно может перекрыть первое или зависнуть).
    # Сразу кидаем в консоль.
    if _patched_qmessagebox_critical.active_count > 0:
        _force_console_and_print(f"{title} [CASCADE/RECURSIVE ERROR]", text)
        # Возвращаем код отмены, так как GUI не был показан
        return QtWidgets.QMessageBox.StandardButton.Abort
    # Увеличиваем счетчик активных окон
    _patched_qmessagebox_critical.active_count += 1
    try:
        # 1. Подготовка сообщения
        parts = text.split('\n\n', 1)
        header = parts[0]
        details = text if len(parts) < 2 else text
        main_text = (
            f"{header}\n\n"
            "Система обнаружила критическую ошибку.\n"
            "ЗАЩИТА: Если это окно зависнет или возникнут новые ошибки, откроется консоль."
        )
        msg_box = QtWidgets.QMessageBox(parent)
        msg_box.setIcon(QtWidgets.QMessageBox.Icon.Critical)
        msg_box.setWindowTitle(title)
        msg_box.setText(main_text)
        msg_box.setDetailedText(details)
        # 2. Кнопки
        copy_btn = msg_box.addButton("Скопировать ошибку", QtWidgets.QMessageBox.ButtonRole.ActionRole)
        close_btn = msg_box.addButton("Закрыть", QtWidgets.QMessageBox.ButtonRole.RejectRole)
        kill_btn = msg_box.addButton("Kill Process", QtWidgets.QMessageBox.ButtonRole.DestructiveRole)
        msg_box.setDefaultButton(close_btn)
        # 3. Логика копирования
        def copy_action():
            QtWidgets.QApplication.clipboard().setText(text)
            copy_btn.setText("Скопировано!")
            copy_btn.setEnabled(False)
            QTimer.singleShot(2000, lambda: copy_btn.setText("Скопировать ошибку") or copy_btn.setEnabled(True))
        copy_btn.clicked.connect(copy_action)
        kill_btn.clicked.connect(lambda: os._exit(1))
        # 4. WATCHDOG (Сторожевой пес) - защита от зависания самого GUI
        shared_state = {"last_beat": time.monotonic(), "running": True}
        # GUI Heartbeat
        heartbeat_timer = QTimer(msg_box)
        heartbeat_timer.timeout.connect(lambda: shared_state.update({"last_beat": time.monotonic()}))
        heartbeat_timer.start(500)
        def watchdog_guard():
            time.sleep(1.5)
            while shared_state["running"]:
                time.sleep(1.0)
                if not shared_state["running"]: break
                # Если пульс GUI пропал на 5 секунд
                if time.monotonic() - shared_state["last_beat"] > 5.0:
                    _force_console_and_print(f"{title} [GUI DEADLOCK]", text)
                    shared_state["running"] = False
                    break
        t_dog = threading.Thread(target=watchdog_guard, daemon=True)
        t_dog.start()
        return msg_box.exec()
    except Exception as e:
        # Если само создание окна упало, тоже пишем в консоль
        _force_console_and_print(f"{title} [FAILED TO SHOW GUI]", f"Error showing box: {e}\nOriginal: {text}")
        return QtWidgets.QMessageBox.StandardButton.Abort
    finally:
        # Всегда освобождаем счетчик при выходе, даже при ошибке
        _patched_qmessagebox_critical.active_count -= 1
        # Очистка ресурсов watchdog
        if 'shared_state' in locals():
            shared_state["running"] = False
        if 'heartbeat_timer' in locals():
            heartbeat_timer.stop()
def get_original(name: str):
    """
    Публичный, безопасный интерфейс для доступа к оригинальным,
    непатченным функциям, сохраненным в словаре _original.
    """
    return _original.get(name)
def apply():
    if hasattr(builtins, '_os_patched'): return
    print("--- [Архитектурный Патч] Применение универсального патча для файловой системы... ---")
    # --- ИНИЦИАЛИЗАЦИЯ НОТИФИКАТОРА (НОВОЕ) ---
    global _global_notifier
    # Проверяем наличие QApplication, так как apply может вызываться в тестах без GUI
    if QtWidgets.QApplication.instance() and _global_notifier is None:
        _global_notifier = DeadlockNotifier()
    # -------------------------------------------
    os.path = HybridPath()
    builtins.open = _patched_open
    os.exists = _patched_exists
    os.listdir = _patched_listdir
    os.makedirs = _patched_makedirs
    os.remove = _patched_remove
    os.rename = _patched_rename
    os.replace = _patched_replace
    os.isdir = _patched_isdir
    os.isfile = _patched_isfile
    os.copy_to_mem = copy_to_mem
    os.write_bytes_to_mem = write_bytes_to_mem
    os.copy_from_mem = copy_from_mem
    print("--- [Архитектурный Патч] Имплантация адаптера в zipfile.ZipFile... ---")
    _original['zipfile_init'] = zipfile.ZipFile.__init__
    zipfile.ZipFile.__init__ = _patched_zipfile_init
    _install_qt_message_handler()
    if sys.platform == "win32":
        try:
            print("--- [Архитектурный Патч] Применение патча для asyncio.WindowsSelectorEventLoopPolicy... ---")
            loop_class = asyncio.WindowsSelectorEventLoopPolicy._loop_factory
            _original['windows_selector_loop_close'] = loop_class.close
            def _patched_windows_loop_close(self):
                if not hasattr(self, '_ssock') or self._ssock is None:
                    return
                _original['windows_selector_loop_close'](self)
            loop_class.close = _patched_windows_loop_close
        except (ImportError, AttributeError) as e:
            print(f"--- [Архитектурный Патч] Не удалось применить патч для asyncio: {e} ---")
    print("--- [Архитектурный Патч] Применение патча для QMessageBox.critical... ---")
    _original["qmessagebox_critical"] = QtWidgets.QMessageBox.critical
    QtWidgets.QMessageBox.critical = _patched_qmessagebox_critical
    print("--- [Архитектурный Патч] Применение патча для sqlite3.connect... ---")
    sqlite3.connect = _patched_sqlite3_connect
    builtins._os_patched = True
    print("--- [Архитектурный Патч] 'os' теперь полностью поддерживает 'mem://'. ---")