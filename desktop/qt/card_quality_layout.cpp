#include "card_quality.h"
#include <QCheckBox>
#include <QHeaderView>
#include <QHBoxLayout>
#include <QLineEdit>
#include <QSplitter>
#include <QVBoxLayout>

namespace {
QVBoxLayout *column(QWidget *w, int margin, int spacing) {
    auto *layout = new QVBoxLayout(w);
    layout->setContentsMargins(margin,margin,margin,margin);
    layout->setSpacing(spacing);
    return layout;
}
QLabel *label(const QString &text, const QString &id = {}) {
    auto *w = new QLabel(text);
    w->setTextFormat(Qt::PlainText);
    if (!id.isEmpty()) w->setObjectName(id);
    return w;
}
QPushButton *button(QLayout *layout, const QString &text, const QString &id = {}) {
    auto *b = new QPushButton(text);
    if (!id.isEmpty()) b->setObjectName(id);
    layout->addWidget(b);
    return b;
}
QPushButton *pending(QLayout *layout, const QString &text) {
    auto *b = button(layout,text);
    b->setEnabled(false);
    b->setToolTip("Действие ещё не подключено");
    return b;
}
QTableWidget *table(const QString &id,const QStringList &headers,const QList<int> &widths) {
    auto *w = new QTableWidget(0,headers.size());
    w->setObjectName(id);
    w->setHorizontalHeaderLabels(headers);
    w->setEditTriggers(QAbstractItemView::NoEditTriggers);
    w->setSelectionBehavior(QAbstractItemView::SelectRows);
    w->setSelectionMode(QAbstractItemView::SingleSelection);
    w->setAlternatingRowColors(true);
    w->verticalHeader()->hide();
    auto *header = w->horizontalHeader();
    for (int i=0;i<widths.size();++i) {
        header->setSectionResizeMode(i,widths[i] > 0 ? QHeaderView::Interactive : QHeaderView::Stretch);
        if (widths[i] > 0) w->setColumnWidth(i,widths[i]);
    }
    return w;
}
}

QWidget *CardQuality::buildConsistency() {
    auto *page = new QWidget;
    auto *root = column(page,6,6);
    auto *toolbar = new QHBoxLayout;
    pending(toolbar,"🔎 Проверить всю книгу");
    auto *issues = new QCheckBox("Только проблемы");
    issues->setChecked(true);
    issues->setEnabled(false);
    toolbar->addWidget(issues);
    toolbar->addWidget(label("Поиск:"));
    auto *search = new QLineEdit;
    search->setPlaceholderText("оригинал или перевод");
    search->setMaximumWidth(300);
    search->setEnabled(false);
    toolbar->addWidget(search);
    toolbar->addStretch();
    termStatus_ = label("Ещё не проверено","card_consistency_status");
    toolbar->addWidget(termStatus_);
    root->addLayout(toolbar);
    termSummary_ = label("Чтение сведений о главах…","card_consistency_summary");
    termSummary_->setWordWrap(true);
    root->addWidget(termSummary_);
    auto *split = new QSplitter(Qt::Vertical);
    split->setChildrenCollapsible(false);
    auto *terms = table("card_consistency_terms",
        {"Статус","Оригинал","По глоссарию","Фактические формы","Совпало","Проблем","Вхождений","Глав"},
        {130,0,0,0,90,90,90,90});
    split->addWidget(terms);
    auto *details = new QWidget;
    auto *layout = column(details,0,4);
    auto *bar = new QHBoxLayout;
    auto *hint = label("Выберите термин");
    hint->setWordWrap(true);
    bar->addWidget(hint,1);
    pending(bar,"←")->setFixedWidth(34);
    auto *pageInfo = label("—");
    pageInfo->setMinimumWidth(92);
    pageInfo->setAlignment(Qt::AlignCenter);
    bar->addWidget(pageInfo);
    pending(bar,"→")->setFixedWidth(34);
    pending(bar,"✓ Допустимая форма");
    pending(bar,"✗ Не считать формой");
    layout->addLayout(bar);
    layout->addWidget(table("card_consistency_evidence",
        {"Глава","Статус","Source-фрагмент","Перевод","Форма","Вхождений"},
        {170,120,0,0,150,80}),1);
    split->addWidget(details);
    split->setStretchFactor(0,2);
    split->setStretchFactor(1,3);
    root->addWidget(split,1);
    return page;
}

QWidget *CardQuality::buildReview() {
    auto *page = new QWidget;
    auto *root = column(page,6,6);
    auto *intro = label("Вторая линия контроля готового перевода. Быстрая проверка выполняется локально в режиме чтения. Смысл, Книга, Литредактор и Alice пока не подключены.");
    intro->setWordWrap(true);
    root->addWidget(intro);
    auto *actions = new QHBoxLayout;
    quick_ = button(actions,"⚡ Быстрая","card_review_quick");
    quick_->setEnabled(false);
    for (const auto &title : QStringList{"🧠 Смысл","📚 Книга","✍ Литредактор","✨ Alice худредакт"})
        pending(actions,title);
    actions->addStretch();
    stop_ = button(actions,"⏹ Стоп","card_review_stop");
    stop_->setEnabled(false);
    root->addLayout(actions);
    reviewSummary_ = label("—","card_review_summary");
    reviewSummary_->setWordWrap(true);
    root->addWidget(reviewSummary_);
    progress_ = new QProgressBar;
    progress_->setRange(0,0);
    progress_->hide();
    root->addWidget(progress_);
    reviewTable_ = table("card_review_findings",
        {"Слой","Source","Глава","Тип","Важность","Описание","Фрагмент"},
        {110,75,170,170,90,0,0});
    root->addWidget(reviewTable_,1);
    auto *pager = new QHBoxLayout;
    prev_ = button(pager,"←","card_review_prev");
    next_ = button(pager,"→","card_review_next");
    pageLabel_ = label("0 / 0");
    pager->addWidget(pageLabel_);
    pager->addStretch();
    pending(pager,"Применить безопасные правки главы");
    pending(pager,"Открыть главу");
    root->addLayout(pager);
    details_ = new QPlainTextEdit;
    details_->setObjectName("card_review_details");
    details_->setReadOnly(true);
    details_->setMaximumBlockCount(2000);
    details_->setMaximumHeight(190);
    details_->setPlaceholderText("Выберите проблему, чтобы увидеть evidence и технические детали.");
    root->addWidget(details_);
    connect(quick_,&QPushButton::clicked,this,&CardQuality::start);
    connect(stop_,&QPushButton::clicked,this,[this]{abort("Проверка остановлена");});
    connect(prev_,&QPushButton::clicked,this,[this]{--page_;render();});
    connect(next_,&QPushButton::clicked,this,[this]{++page_;render();});
    connect(reviewTable_,&QTableWidget::itemSelectionChanged,this,&CardQuality::showDetail);
    render();
    return page;
}
