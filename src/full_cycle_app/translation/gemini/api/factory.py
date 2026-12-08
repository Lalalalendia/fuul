import importlib


def _get_strategy_class(package_name: str, class_name: str, strategy_kind: str):
    # Gemini is the built-in provider used by Full Cycle. Keep a real import
    # edge so frozen-app analyzers (PyInstaller, cx_Freeze, etc.) include the
    # handler even though the generic registry is intentionally lazy.
    if package_name == '.handlers' and class_name == 'GeminiApiHandler':
        from .handlers.gemini import GeminiApiHandler
        return GeminiApiHandler

    package = importlib.import_module(package_name, __package__)
    try:
        return getattr(package, class_name)
    except AttributeError as exc:
        raise ValueError(f"{strategy_kind} '{class_name}' не найден.") from exc


def get_api_handler_class(handler_name: str):
    # Возвращает API handler через lazy registry api.handlers без второго списка классов в factory.
    return _get_strategy_class('.handlers', handler_name, 'Обработчик API')


def get_server_class(server_name: str):
    # Возвращает server strategy только при явном запросе запуска server-path.
    return _get_strategy_class('.servers', server_name, 'Сервер')
