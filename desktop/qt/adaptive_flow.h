#pragma once
#include <QLayout>
#include <QList>
#include <QWidgetItem>

// A width-dependent toolbar with a minimum width of one control, not the
// sum of all controls. Hidden actions do not consume space.
class AdaptiveFlow final : public QLayout {
public:
    AdaptiveFlow() {
        setContentsMargins(0, 0, 0, 0);
        setSpacing(5);
    }
    ~AdaptiveFlow() override {
        while (auto *item = takeAt(0)) delete item;
    }
    void addItem(QLayoutItem *item) override {
        items_.append(item);
        invalidate();
    }
    int count() const override { return static_cast<int>(items_.size()); }
    QLayoutItem *itemAt(int index) const override {
        return index >= 0 && index < items_.size() ? items_.at(index) : nullptr;
    }
    QLayoutItem *takeAt(int index) override {
        return index >= 0 && index < items_.size() ? items_.takeAt(index) : nullptr;
    }
    Qt::Orientations expandingDirections() const override { return Qt::Horizontal; }
    bool hasHeightForWidth() const override { return true; }
    int heightForWidth(int width) const override {
        return arrange(QRect(0, 0, width, 0), true);
    }
    QSize minimumSize() const override {
        QSize result(0, 0);
        for (auto *item : items_) {
            if (!item->isEmpty()) result = result.expandedTo(item->minimumSize());
        }
        const auto m = contentsMargins();
        return result + QSize(m.left() + m.right(), m.top() + m.bottom());
    }
    QSize sizeHint() const override { return minimumSize(); }
    void setGeometry(const QRect &rect) override {
        QLayout::setGeometry(rect);
        arrange(rect, false);
    }
private:
    int arrange(const QRect &rect, bool measure) const {
        const auto m = contentsMargins();
        const QRect area = rect.marginsRemoved(m);
        const int right = area.x() + qMax(0, area.width());
        int x = area.x(), y = area.y(), line = 0;
        for (auto *item : items_) {
            if (item->isEmpty()) continue;
            const auto hint = item->sizeHint().expandedTo(item->minimumSize());
            const int width = qMin(hint.width(), qMax(0, area.width()));
            if (x != area.x() && x + width > right) {
                x = area.x();
                y += line + spacing();
                line = 0;
            }
            if (!measure) item->setGeometry(QRect(QPoint(x, y), QSize(width, hint.height())));
            x += width + spacing();
            line = qMax(line, hint.height());
        }
        return y + line - rect.y() + m.bottom();
    }
    QList<QLayoutItem*> items_;
};
