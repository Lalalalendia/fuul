from __future__ import annotations

from collections import defaultdict
from datetime import datetime

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QFontMetrics, QPainter, QPainterPath, QPen
from PyQt6.QtWidgets import QWidget

from ..charts import downsample_minmax


class StatisticsChartWidget(QWidget):
    """Small dependency-free line chart for the Statistics tab."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._points: list[dict] = []
        self._parsed_points: list[tuple] = []
        self._series_points: dict[str, list[tuple]] = {}
        self._ad_periods: list[dict] = []
        self._parsed_ad_periods: list[tuple] = []
        self._title = ""
        self._y_label = ""
        self._empty_text = "Нет данных для выбранного диапазона"
        self.setMinimumHeight(300)

    def clear(self, text: str = "Нет данных для выбранного диапазона") -> None:
        self._points = []
        self._parsed_points = []
        self._series_points = {}
        self._ad_periods = []
        self._parsed_ad_periods = []
        self._empty_text = str(text or "Нет данных")
        self.update()

    def set_points(self, points: list[dict], *, title: str = "", y_label: str = "") -> None:
        self._points = [dict(item) for item in (points or [])]
        parsed: list[tuple] = []
        series_points: dict[str, list[tuple]] = defaultdict(list)
        for item in self._points:
            dt = self._parse_date(item.get("stat_date"))
            try:
                value = float(item.get("value") or 0)
            except Exception:
                continue
            if dt is None:
                continue
            series = str(item.get("series") or "Всего")
            parsed.append((dt, value, series))
            series_points[series].append((dt, value))
        for values in series_points.values():
            values.sort(key=lambda item: item[0])
        self._parsed_points = parsed
        self._series_points = dict(series_points)
        self._title = str(title or "")
        self._y_label = str(y_label or "")
        self.update()

    def set_ad_periods(self, periods: list[dict]) -> None:
        """Highlight persisted advertising periods behind the statistic series."""
        self._ad_periods = [dict(item) for item in (periods or [])]
        parsed: list[tuple] = []
        for item in self._ad_periods:
            start = self._parse_date(item.get("start_date"))
            end = self._parse_date(item.get("end_date"))
            if start is not None and end is not None and end >= start:
                parsed.append((start, end))
        self._parsed_ad_periods = parsed
        self.update()

    @staticmethod
    def _parse_date(value: str):
        try:
            return datetime.strptime(str(value or "")[:10], "%Y-%m-%d").date()
        except Exception:
            return None

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        rect = self.rect()
        painter.fillRect(rect, self.palette().base())

        title_h = 28
        left = 74
        right = 24
        top = 16 + title_h
        bottom = 48
        plot = QRectF(left, top, max(10, rect.width() - left - right), max(10, rect.height() - top - bottom))

        if self._title:
            font = painter.font()
            font.setBold(True)
            painter.setFont(font)
            painter.drawText(QRectF(8, 6, rect.width() - 16, title_h), Qt.AlignmentFlag.AlignCenter, self._title)
            font.setBold(False)
            painter.setFont(font)

        valid = self._parsed_points
        if not valid:
            painter.drawText(plot, Qt.AlignmentFlag.AlignCenter, self._empty_text)
            return

        dates = [item[0] for item in valid]
        values = [item[1] for item in valid]
        min_date, max_date = min(dates), max(dates)
        date_span = max(1, (max_date - min_date).days)
        min_value, max_value = min(values), max(values)
        if min_value >= 0:
            min_value = 0.0
        if max_value <= min_value:
            max_value = min_value + 1.0
        value_span = max_value - min_value
        pad = value_span * 0.05
        if min_value < 0:
            min_value -= pad
        max_value += pad
        value_span = max_value - min_value

        # Advertising is shown as a translucent background band.  The chart remains
        # about the selected metric; the band only marks when a paid campaign was active.
        if self._parsed_ad_periods:
            ad_color = QColor(self.palette().highlight().color())
            ad_color.setAlpha(38)
            for start, end in self._parsed_ad_periods:
                if end < min_date or start > max_date:
                    continue
                start = max(start, min_date)
                end = min(end, max_date)
                x1 = plot.left() + ((start - min_date).days / date_span) * plot.width()
                # Include the final advertising day visually.
                end_days = min(date_span, (end - min_date).days + 1)
                x2 = plot.left() + (end_days / date_span) * plot.width()
                if x2 <= x1:
                    x2 = x1 + 3.0
                painter.fillRect(QRectF(x1, plot.top(), max(3.0, x2 - x1), plot.height()), ad_color)

        axis = QPen(self.palette().mid().color())
        axis.setWidth(1)
        painter.setPen(axis)
        painter.drawLine(plot.bottomLeft(), plot.topLeft())
        painter.drawLine(plot.bottomLeft(), plot.bottomRight())

        fm = QFontMetrics(painter.font())
        grid_pen = QPen(self.palette().midlight().color())
        grid_pen.setStyle(Qt.PenStyle.DotLine)
        for idx in range(6):
            frac = idx / 5
            y = plot.bottom() - frac * plot.height()
            value = min_value + frac * value_span
            painter.setPen(grid_pen)
            painter.drawLine(QPointF(plot.left(), y), QPointF(plot.right(), y))
            painter.setPen(self.palette().text().color())
            label = self._format_number(value)
            painter.drawText(QRectF(2, y - fm.height() / 2, left - 8, fm.height()), Qt.AlignmentFlag.AlignRight, label)

        for idx in range(5):
            frac = idx / 4
            days = round(frac * date_span)
            dt = min_date.fromordinal(min_date.toordinal() + days)
            x = plot.left() + frac * plot.width()
            painter.setPen(self.palette().text().color())
            label = dt.strftime("%d.%m.%y")
            w = fm.horizontalAdvance(label) + 8
            painter.drawText(QRectF(x - w / 2, plot.bottom() + 7, w, fm.height() + 3), Qt.AlignmentFlag.AlignCenter, label)

        series_map = self._series_points
        names = sorted(series_map)
        # At most roughly one retained point per horizontal pixel.  The reducer
        # preserves local min/max values, so spikes survive even on multi-year
        # histories while repaint cost stays bounded by widget width.
        max_points_per_series = max(120, min(1600, int(max(1.0, plot.width()))))
        rendered: dict[str, list[tuple]] = {}
        for name in names:
            rendered[name] = downsample_minmax(
                series_map[name], max_points=max_points_per_series
            )
        rendered_point_count = sum(len(points) for points in rendered.values())
        draw_markers = rendered_point_count <= 650

        for sidx, name in enumerate(names):
            color = QColor.fromHsv((sidx * 53) % 360, 180, 200)
            pen = QPen(color)
            pen.setWidth(2)
            painter.setPen(pen)
            points = rendered[name]
            path = QPainterPath()
            first = True
            for dt, value in points:
                x = plot.left() + ((dt - min_date).days / date_span) * plot.width()
                y = plot.bottom() - ((value - min_value) / value_span) * plot.height()
                if first:
                    path.moveTo(x, y)
                    first = False
                else:
                    path.lineTo(x, y)
            painter.drawPath(path)
            if draw_markers:
                for dt, value in points:
                    x = plot.left() + ((dt - min_date).days / date_span) * plot.width()
                    y = plot.bottom() - ((value - min_value) / value_span) * plot.height()
                    painter.drawEllipse(QPointF(x, y), 2.5, 2.5)

        if len(names) <= 12:
            x = plot.left() + 6
            y = plot.top() + 6
            for sidx, name in enumerate(names):
                color = QColor.fromHsv((sidx * 53) % 360, 180, 200)
                painter.fillRect(QRectF(x, y + 3, 12, 8), color)
                painter.setPen(self.palette().text().color())
                text = name if len(name) <= 38 else name[:35] + "…"
                painter.drawText(QRectF(x + 17, y, max(60, plot.width() - 25), fm.height()), Qt.AlignmentFlag.AlignLeft, text)
                y += fm.height() + 2
                if y > plot.bottom() - fm.height():
                    break

        if self._y_label:
            painter.save()
            painter.translate(14, plot.center().y())
            painter.rotate(-90)
            painter.drawText(QRectF(-plot.height() / 2, -10, plot.height(), 20), Qt.AlignmentFlag.AlignCenter, self._y_label)
            painter.restore()

    @staticmethod
    def _format_number(value: float) -> str:
        av = abs(value)
        if av >= 1_000_000:
            return f"{value / 1_000_000:.1f}M"
        if av >= 1_000:
            return f"{value / 1_000:.1f}k"
        if av >= 100:
            return f"{value:.0f}"
        if av >= 10:
            return f"{value:.1f}"
        return f"{value:.2f}"
