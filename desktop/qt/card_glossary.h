#pragma once
#include <QWidget>
#include <QJsonObject>
#include <QJsonArray>
#include <QLabel>
#include <QPushButton>
#include <QTableWidget>

class GlossaryPage final : public QWidget {
public:
    explicit GlossaryPage(QWidget *parent = nullptr);
    void setSnapshot(const QJsonObject &value);
private:
    void render();
    int totalPages() const;
    void changePage(int page);
    QJsonArray rows_;
    QList<int> order_;
    int column_ = 0, page_ = 0;
    Qt::SortOrder direction_ = Qt::AscendingOrder;
    QLabel *status_ = nullptr, *warning_ = nullptr, *pageInfo_ = nullptr;
    QTableWidget *table_ = nullptr;
    QPushButton *first_ = nullptr, *prev_ = nullptr, *next_ = nullptr, *last_ = nullptr;
};
