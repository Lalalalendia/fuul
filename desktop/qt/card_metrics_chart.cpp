#include "card_metrics.h"
#include <QDate>
#include <QPainter>
#include <QPainterPath>
#include <algorithm>

BookmarkChart::BookmarkChart(QWidget *parent) : QWidget(parent) {
    setMinimumHeight(340);
}

void BookmarkChart::setPoints(const QJsonArray &points) {
    points_ = points;
    update();
}

void BookmarkChart::paintEvent(QPaintEvent *) {
    QPainter painter(this);
    painter.setRenderHint(QPainter::Antialiasing,true);
    painter.fillRect(rect(),palette().base());
    painter.setPen(palette().text().color());
    const QRectF plot(74,44,qMax(10,width()-98),qMax(10,height()-92));
    auto font = painter.font();
    font.setBold(true);
    painter.setFont(font);
    painter.drawText(QRectF(8,6,width()-16,28),Qt::AlignCenter,"Накопительное количество закладок");
    font.setBold(false);
    painter.setFont(font);

    QList<QPair<QDate,qint64>> valid;
    qint64 maximum = 0;
    for (const auto &item : points_) {
        const auto row = item.toObject();
        const auto date = QDate::fromString(row["stat_date"].toString(),Qt::ISODate);
        if (!date.isValid()) continue;
        const auto value = qMax<qint64>(0,row["bookmarks_total"].toInteger());
        maximum = qMax(maximum,value);
        valid.append({date,value});
    }
    if (valid.isEmpty()) {
        painter.drawText(plot,Qt::AlignCenter,"Нет сохранённой статистики по этой книге");
        return;
    }
    const auto first = valid.first().first;
    const auto last = valid.last().first;
    const auto span = qMax<qint64>(1,first.daysTo(last));
    const auto top = qMax(1.0,double(maximum)*1.05);
    for (int i=0; i<=4; ++i) {
        const double ratio = i/4.0;
        const double y = plot.bottom()-ratio*plot.height();
        painter.setPen(palette().mid().color());
        painter.drawLine(QPointF(plot.left(),y),QPointF(plot.right(),y));
        painter.setPen(palette().text().color());
        painter.drawText(QRectF(0,y-10,plot.left()-8,20),Qt::AlignRight|Qt::AlignVCenter,
                         QString::number(top*ratio,'f',0));
    }
    painter.drawText(QRectF(plot.left(),plot.bottom()+6,100,24),Qt::AlignLeft,first.toString("dd.MM.yyyy"));
    if (last != first)
        painter.drawText(QRectF(plot.right()-100,plot.bottom()+6,100,24),Qt::AlignRight,last.toString("dd.MM.yyyy"));
    QPainterPath line;
    bool started = false;
    QPointF lastPoint;
    for (const auto &point : valid) {
        const QPointF at(plot.left()+double(first.daysTo(point.first))/double(span)*plot.width(),
                         plot.bottom()-double(point.second)/top*plot.height());
        if (!started) { line.moveTo(at); started = true; }
        else line.lineTo(at);
        lastPoint = at;
    }
    painter.setPen(QPen(QColor("#2563eb"),2));
    painter.drawPath(line);
    if (valid.size() == 1) painter.drawEllipse(lastPoint,3,3);
}
