from __future__ import annotations

_STAGE_LABELS = {
    "project": "Проект",
    "source": "Источник",
    "translator": "Перевод",
    "checker": "Проверка",
    "publisher": "Публикация",
}

_STATUS_LABELS = {
    "ready": "Готов",
    "source_running": "Сбор TOC",
    "toc_ready": "TOC готов",
    "text_running": "Сбор текста",
    "text_ready": "Текст собран",
    "text_partial": "Текст частично",
    "translation_preparing": "Подготовка перевода",
    "glossary_preparing": "Подготовка глоссария",
    "glossary_running": "Генерация глоссария",
    "glossary_ready": "Глоссарий готов",
    "glossary_stopped": "Глоссарий остановлен",
    "translation_running": "Перевод",
    "translation_ready": "Перевод готов",
    "translation_partial": "Перевод частично",
    "translation_stopped": "Перевод остановлен",
    "publish_running": "Выкладка",
    "publish_ready": "Выкладка готова",
    "publish_partial": "Выкладка частично",
    "publish_stopped": "Выкладка остановлена",
    "failed": "Ошибка",
}

_LIFECYCLE_LABELS = {
    "active": "Активный",
    "completed": "Завершён",
    "archive": "Архив",
}

__all__ = ["_STAGE_LABELS", "_STATUS_LABELS", "_LIFECYCLE_LABELS"]
