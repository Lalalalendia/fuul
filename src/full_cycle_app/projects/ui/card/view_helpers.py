from __future__ import annotations
from datetime import datetime
from PyQt6.QtGui import QBrush, QColor
_LIFECYCLE_LABELS = {'active': 'Активный', 'completed': 'Завершён', 'archive': 'Архив'}

def _format_schedule_short(value: str) -> str:
    try:
        dt = datetime.fromisoformat(str(value or '').strip())
    except (TypeError, ValueError):
        return ''
    return dt.strftime('%d.%m %H:%M')
_STATUS_COLORS = {'ok': QColor('#218c4f'), 'warn': QColor('#b27600'), 'error': QColor('#c23b3b'), 'link': QColor('#2f6fba')}

def _status_brush_for(kind: str) -> QBrush | None:
    color = _STATUS_COLORS.get(str(kind or ''))
    return QBrush(color) if color is not None else None

def _format_number_ranges(values: list[int]) -> str:
    numbers = sorted({int(value) for value in values if int(value or 0) > 0})
    if not numbers:
        return '—'
    ranges: list[str] = []
    start = prev = numbers[0]
    for value in numbers[1:]:
        if value == prev + 1:
            prev = value
            continue
        ranges.append(f'#{start}' if start == prev else f'#{start}–{prev}')
        start = prev = value
    ranges.append(f'#{start}' if start == prev else f'#{start}–{prev}')
    return ', '.join(ranges)
