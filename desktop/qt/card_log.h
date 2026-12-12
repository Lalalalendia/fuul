#pragma once
#include <QWidget>
#include <QComboBox>
#include <QLabel>
#include <QLineEdit>
#include <QListWidget>
#include <QPlainTextEdit>

class CardLog final : public QWidget {
public:
    explicit CardLog(QWidget *parent = nullptr);
    void record(const QString &severity, const QString &category,
                const QString &title, const QString &detail);
private:
    struct Event {
        QString time, severity, category, title, detail;
    };
    void filter();
    void showDetail();
    void clear();
    QList<Event> events_;
    QComboBox *filter_ = nullptr;
    QLineEdit *query_ = nullptr;
    QLabel *summary_ = nullptr;
    QListWidget *list_ = nullptr;
    QPlainTextEdit *details_ = nullptr, *raw_ = nullptr;
};
