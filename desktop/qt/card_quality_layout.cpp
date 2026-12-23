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
    termStart_ = button(toolbar,"🔎 Проверить всю книгу","card_consistency_start");
    termStart_->setEnabled(false);
    termStop_ = button(toolbar,"Стоп","card_consistency_stop");
    termStop_->setEnabled(false);
    termIssues_ = new QCheckBox("Требуют проверки");
    termIssues_->setObjectName("card_consistency_issues");
    termIssues_->setChecked(true);
    toolbar->addWidget(termIssues_);
    toolbar->addWidget(label("Поиск:"));
    termSearch_ = new QLineEdit;
    termSearch_->setObjectName("card_consistency_search");
    termSearch_->setPlaceholderText("оригинал или перевод");
    termSearch_->setClearButtonEnabled(true);
    termSearch_->setMaximumWidth(260);
    toolbar->addWidget(termSearch_);
    toolbar->addStretch();
    termStatus_ = label("Ещё не проверено","card_consistency_status");
    toolbar->addWidget(termStatus_);
    root->addLayout(toolbar);
    termSummary_ = label("Чтение сведений о главах…","card_consistency_summary");
    termSummary_->setWordWrap(true);
    root->addWidget(termSummary_);
    termProgress_ = new QProgressBar;
    termProgress_->setRange(0,0);
    termProgress_->hide();
    root->addWidget(termProgress_);
    auto *split = new QSplitter(Qt::Vertical);
    split->setChildrenCollapsible(false);
    auto *termPane = new QWidget;
    auto *termLayout = column(termPane,0,4);
    termTable_ = table("card_consistency_terms",
        {"Статус","Оригинал","По глоссарию","Найденные формы","Совпало","Проверить","Вхождений","Глав"},
        {130,0,0,0,90,90,90,90});
    termLayout->addWidget(termTable_,1);
    auto *termPager = new QHBoxLayout;
    termPrev_ = button(termPager,"←","card_consistency_term_prev");
    termNext_ = button(termPager,"→","card_consistency_term_next");
    termPageLabel_ = label("0 / 0","card_consistency_term_page");
    termPager->addWidget(termPageLabel_);
    termPager->addStretch();
    termLayout->addLayout(termPager);
    split->addWidget(termPane);
    auto *details = new QWidget;
    auto *layout = column(details,0,4);
    auto *bar = new QHBoxLayout;
    termHint_ = label("Выберите термин");
    termHint_->setWordWrap(true);
    bar->addWidget(termHint_,1);
    evidencePrev_ = button(bar,"←","card_consistency_evidence_prev");
    evidenceNext_ = button(bar,"→","card_consistency_evidence_next");
    evidencePageLabel_ = label("0 / 0","card_consistency_evidence_page");
    bar->addWidget(evidencePageLabel_);
    evidenceOpen_=button(bar,"Открыть главу","card_consistency_open_chapter");
    evidenceOpen_->setEnabled(false);
    layout->addLayout(bar);
    termEvidence_ = table("card_consistency_evidence",
        {"Источник / глава","Статус","Source-фрагмент","Перевод","Форма","Вхождений"},
        {140,115,0,0,150,80});
    termEvidence_->setWordWrap(true);
    termEvidence_->verticalHeader()->setSectionResizeMode(QHeaderView::ResizeToContents);
    layout->addWidget(termEvidence_,1);
    split->addWidget(details);
    split->setStretchFactor(0,2);
    split->setStretchFactor(1,3);
    root->addWidget(split,1);
    auto *note=label("Локальная лексическая проверка. Расхождение требует просмотра: допустимы склонения, местоимения и контекстные замены. Правила глоссария и главы не изменяются.");
    note->setWordWrap(true);
    root->addWidget(note);
    connect(termStart_,&QPushButton::clicked,this,&CardQuality::startConsistency);
    connect(termStop_,&QPushButton::clicked,this,[this]{abort("Проверка остановлена");});
    connect(termIssues_,&QCheckBox::toggled,this,[this]{termPage_=0;renderTerms();});
    connect(termSearch_,&QLineEdit::textChanged,this,[this]{termPage_=0;renderTerms();});
    connect(termPrev_,&QPushButton::clicked,this,[this]{--termPage_;renderTerms();});
    connect(termNext_,&QPushButton::clicked,this,[this]{++termPage_;renderTerms();});
    connect(termTable_,&QTableWidget::itemSelectionChanged,this,[this]{evidencePage_=0;renderEvidence();});
    connect(evidencePrev_,&QPushButton::clicked,this,[this]{--evidencePage_;renderEvidence();});
    connect(evidenceNext_,&QPushButton::clicked,this,[this]{++evidencePage_;renderEvidence();});
    connect(termEvidence_,&QTableWidget::itemSelectionChanged,this,&CardQuality::updateChapterActions);
    connect(evidenceOpen_,&QPushButton::clicked,this,[this]{openSelectedChapter(termEvidence_);});
    connect(termEvidence_,&QTableWidget::cellDoubleClicked,this,[this](int,int){openSelectedChapter(termEvidence_);});
    clearConsistency();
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
    reviewOpen_=button(pager,"Открыть главу","card_review_open_chapter");
    reviewOpen_->setEnabled(false);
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
    connect(reviewOpen_,&QPushButton::clicked,this,[this]{openSelectedChapter(reviewTable_);});
    connect(reviewTable_,&QTableWidget::cellDoubleClicked,this,[this](int,int){openSelectedChapter(reviewTable_);});
    render();
    return page;
}
