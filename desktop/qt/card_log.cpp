#include "card_log.h"
#include <QDateTime>
#include <QHBoxLayout>
#include <QPushButton>
#include <QSplitter>
#include <QTabWidget>
#include <QVBoxLayout>

namespace {
constexpr int maxEvents = 2000;
QLabel *label(const QString &text) {
    auto *w = new QLabel(text);
    w->setTextFormat(Qt::PlainText);
    w->setTextInteractionFlags(Qt::TextSelectableByMouse);
    return w;
}
QVBoxLayout *column(QWidget *w, int margin, int spacing) {
    auto *layout = new QVBoxLayout(w);
    layout->setContentsMargins(margin,margin,margin,margin);
    layout->setSpacing(spacing);
    return layout;
}
}

CardLog::CardLog(QWidget *parent) : QWidget(parent) {
    auto *root = column(this,4,6);
    auto *actions = new QHBoxLayout;
    actions->addWidget(label("Диагностика проекта"));
    actions->addStretch();
    auto *reset = new QPushButton("Очистить");
    reset->setObjectName("card_log_clear");
    actions->addWidget(reset);
    connect(reset,&QPushButton::clicked,this,&CardLog::clear);
    root->addLayout(actions);
    auto *tabs = new QTabWidget;
    tabs->setObjectName("card_log_tabs");
    root->addWidget(tabs,1);

    auto *eventsPage = new QWidget;
    auto *layout = column(eventsPage,4,6);
    auto *toolbar = new QHBoxLayout;
    filter_ = new QComboBox;
    filter_->setObjectName("card_log_filter");
    filter_->addItems({"Важные","Все события","Проблемы","Ошибки","Gemini","Alice","Задачи","Сеть","Источник","Качество","Rulate"});
    query_ = new QLineEdit;
    query_->setObjectName("card_log_search");
    query_->setPlaceholderText("Поиск по событиям…");
    query_->setClearButtonEnabled(true);
    summary_ = label("Событий пока нет");
    toolbar->addWidget(filter_);
    toolbar->addWidget(query_,1);
    toolbar->addWidget(summary_);
    layout->addLayout(toolbar);
    auto *split = new QSplitter(Qt::Vertical);
    list_ = new QListWidget;
    list_->setObjectName("card_log_events");
    list_->setEditTriggers(QAbstractItemView::NoEditTriggers);
    list_->setWordWrap(true);
    list_->setSpacing(2);
    split->addWidget(list_);
    details_ = new QPlainTextEdit;
    details_->setObjectName("card_log_details");
    details_->setReadOnly(true);
    details_->setMaximumBlockCount(506);
    details_->setPlaceholderText("Выберите событие — здесь будут его технические детали");
    split->addWidget(details_);
    split->setStretchFactor(0,5);
    split->setStretchFactor(1,1);
    split->setSizes({560,130});
    layout->addWidget(split,1);
    tabs->addTab(eventsPage,"События");

    auto *rawPage = new QWidget;
    auto *rawLayout = column(rawPage,4,4);
    rawLayout->addWidget(label("Локальные события карточки и подтверждённые этапы перевода/глоссария. Сырые ответы провайдеров не записываются."));
    raw_ = new QPlainTextEdit;
    raw_->setObjectName("card_log_raw");
    raw_->setReadOnly(true);
    raw_->setMaximumBlockCount(8000);
    rawLayout->addWidget(raw_,1);
    tabs->addTab(rawPage,"Технический лог");

    connect(filter_,&QComboBox::currentTextChanged,this,&CardLog::filter);
    connect(query_,&QLineEdit::textChanged,this,&CardLog::filter);
    connect(list_,&QListWidget::currentRowChanged,this,&CardLog::showDetail);
}

void CardLog::record(const QString &severity,const QString &category,const QString &title,const QString &detail) {
    const auto time = QDateTime::currentDateTime().toString("HH:mm:ss");
    events_.append({time,severity,category,title,detail});
    raw_->appendPlainText(QString("[%1] [%2] [%3] %4 · %5").arg(time,severity,category,title,detail));
    while (events_.size() > maxEvents) events_.removeFirst();
    filter();
    list_->scrollToBottom();
}

void CardLog::filter() {
    list_->clear();
    details_->clear();
    const auto selected = filter_->currentText();
    const auto query = query_->text().trimmed();
    int warnings = 0, errors = 0;
    for (int i=0; i<events_.size(); ++i) {
        const auto &event = events_[i];
        warnings += event.severity == "warning";
        errors += event.severity == "error";
        if (selected == "Важные" && event.severity == "info") continue;
        if (selected == "Проблемы" && event.severity != "warning" && event.severity != "error") continue;
        if (selected == "Ошибки" && event.severity != "error") continue;
        if (filter_->currentIndex() >= 4 && event.category != selected) continue;
        if (!(event.title+" "+event.category+" "+event.detail).contains(query,Qt::CaseInsensitive)) continue;
        auto *item = new QListWidgetItem(QString("%1 · %2 · %3\n%4").arg(event.time,event.category,event.title,event.detail),list_);
        item->setData(Qt::UserRole,i);
    }
    summary_->setText(events_.isEmpty() ? "Событий пока нет" :
        QString("Событий: %1 · предупреждений: %2 · ошибок: %3").arg(events_.size()).arg(warnings).arg(errors));
}

void CardLog::showDetail() {
    const auto *item = list_->currentItem();
    if (!item) { details_->clear(); return; }
    const auto index = item->data(Qt::UserRole).toInt();
    if (index < 0 || index >= events_.size()) return;
    const auto &event = events_[index];
    details_->setPlainText(QString("%1 · %2\n%3\n%4\n%5").arg(event.time,event.category,event.title,event.severity,event.detail));
}
void CardLog::clear() {
    events_.clear();
    raw_->clear();
    filter();
}
