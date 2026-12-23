#include "window.h"
#include "project_card.h"
#include "card_glossary.h"
#include "card_metrics.h"
#include "card_quality.h"
#include "card_log.h"
#include <QApplication>
#include <QClipboard>
#include <QCheckBox>
#include <QDoubleSpinBox>
#include <QFormLayout>
#include <QGroupBox>
#include <QHeaderView>
#include <QHBoxLayout>
#include <QProgressBar>
#include <QPushButton>
#include <QSplitter>
#include <QVBoxLayout>

namespace {
QPushButton *pending(QLayout *layout, const QString &text) {
    auto *b = new QPushButton(text);
    b->setEnabled(false);
    b->setToolTip("Действие ещё не подключено в нативной сборке");
    layout->addWidget(b);
    return b;
}
QVBoxLayout *column(QWidget *w, int margin, int space) {
    auto *layout = new QVBoxLayout(w);
    layout->setContentsMargins(margin, margin, margin, margin);
    layout->setSpacing(space);
    return layout;
}
QTableWidget *table(const QString &id, const QStringList &headers, bool single,
                    const QList<int> &stretch) {
    auto *t = new QTableWidget(0, headers.size());
    t->setObjectName(id);
    t->setHorizontalHeaderLabels(headers);
    t->setSelectionBehavior(QAbstractItemView::SelectRows);
    t->setSelectionMode(single ? QAbstractItemView::SingleSelection : QAbstractItemView::ExtendedSelection);
    t->setEditTriggers(QAbstractItemView::NoEditTriggers);
    t->setAlternatingRowColors(true);
    t->verticalHeader()->hide();
    for (int i = 0; i < headers.size(); ++i)
        t->horizontalHeader()->setSectionResizeMode(i, stretch.contains(i) ? QHeaderView::Stretch : QHeaderView::ResizeToContents);
    return t;
}
QComboBox *combo(QLayout *layout, const QStringList &values) {
    auto *c = new QComboBox;
    c->addItems(values);
    c->setEnabled(false);
    layout->addWidget(c);
    return c;
}
}

void ProjectCard::build() {
    auto *root = column(this, 10, 8);
    tabs_ = new QTabWidget;
    tabs_->setObjectName("card_tabs");
    root->addWidget(tabs_, 1);
    auto *project = new QWidget;
    auto *projectRoot = column(project, 4, 8);
    auto *split = new QSplitter(Qt::Vertical);
    split->setObjectName("card_splitter");
    split->setChildrenCollapsible(false);
    projectRoot->addWidget(split, 1);
    split->addWidget(buildOverview());
    workspace_ = new QTabWidget;
    workspace_->setObjectName("workspace_tabs");
    workspace_->addTab(buildRulate(), "Rulate");
    workspace_->addTab(buildSource(), "Источник");
    split->addWidget(workspace_);
    split->setStretchFactor(0, 0);
    split->setStretchFactor(1, 1);
    split->setSizes({180, 625});
    status_ = new QLabel("Загрузка…");
    status_->setObjectName("card_status");
    projectRoot->addWidget(status_);
    tabs_->addTab(project, "Проект");
    metrics_ = new CardMetrics(tabs_, backend_, database_, account_, project_, this);
    metrics_->configureAdvertising([this](qint64 project){
        auto *window=dynamic_cast<Window*>(parentWidget());
        return window && loaded_ && !failed_ && !controlPending_ &&
            window->editWorkspaceAdSettings(account_,project,this);
    },[this]{maintainAds();});
    glossary_ = new GlossaryPage(dynamic_cast<Window*>(parentWidget()), account_, project_, [this] {
        refreshSource_ = selectedSource();
        failed_ = false;
        loaded_ = false;
        sourceLoaded_ = false;
        updateControls();
        qualityPages_->invalidate();
        request();
    });
    glossary_->setGenerationAction([this]{generateGlossary();});
    tabs_->addTab(glossary_, "Глоссарий");
    cardLog_ = new CardLog;
    qualityPages_ = new CardQuality(tabs_, backend_, database_, account_, project_, cardLog_, this);
    qualityPages_->setChapterAction([this](qint64 source,qint64 chapter){openQualityChapter(source,chapter);});
    tabs_->addTab(cardLog_, "Логи");
    if (const auto *window=dynamic_cast<Window*>(parentWidget()))
        presentTranslationTask(account_,project_,window->translationTask(account_,project_),false);
    connect(sources_, &QTableWidget::itemSelectionChanged, this, &ProjectCard::chooseSource);
    connect(sources_, &QTableWidget::itemChanged, this, &ProjectCard::changeSourceMonitor);
    connect(toc_, &QTableWidget::itemSelectionChanged, this, &ProjectCard::updateSelection);
    connect(toc_, &QTableWidget::cellDoubleClicked, this, &ProjectCard::openSourceChapter);
    connect(toc_, &QTableWidget::cellClicked, this, &ProjectCard::openTranslation);
    connect(rulate_, &QTableWidget::cellClicked, this, &ProjectCard::openRulateChapter);
    connect(rulate_, &QTableWidget::itemSelectionChanged, this, &ProjectCard::updateControls);
    connect(lifecycle_, &QComboBox::activated, this, &ProjectCard::changeLifecycle);
    connect(link_, &QPushButton::clicked, this, [this] { changeLinks(true); });
    connect(unlink_, &QPushButton::clicked, this, [this] { changeLinks(false); });
    connect(collect_, &QPushButton::clicked, this, &ProjectCard::collectText);
    connect(translate_, &QPushButton::clicked, this, &ProjectCard::translateSelected);
    connect(batchReview_, &QPushButton::clicked, this, &ProjectCard::reviewBatchSelected);
    connect(batchRecovery_, &QPushButton::clicked, this, &ProjectCard::recoverBatchSelected);
    connect(preview_, &QPushButton::clicked, this, &ProjectCard::previewPublication);
}

QWidget *ProjectCard::buildOverview() {
    auto *panel = new QWidget;
    auto *top = new QHBoxLayout(panel);
    top->setContentsMargins(0, 0, 0, 0);
    top->setSpacing(8);
    auto *infoGroup = new QGroupBox;
    auto *info = new QFormLayout(infoGroup);
    info->setContentsMargins(8, 6, 8, 6);
    info->setVerticalSpacing(3);
    id_ = new QLabel;
    id_->setObjectName("local_id_label");
    url_ = new QLabel;
    url_->setTextFormat(Qt::PlainText);
    url_->setTextInteractionFlags(Qt::TextSelectableByMouse);
    auto *urlRow = new QWidget;
    auto *urlLayout = new QHBoxLayout(urlRow);
    urlLayout->setContentsMargins(0, 0, 0, 0);
    urlLayout->setSpacing(4);
    urlLayout->addWidget(url_, 1);
    auto *copy = new QPushButton("📋");
    copy->setFixedWidth(30);
    copy->setToolTip("Копировать ссылку Rulate");
    urlLayout->addWidget(copy);
    connect(copy, &QPushButton::clicked, this, [this] {
        if (loaded_ && !failed_ && url_->text() != "—") QApplication::clipboard()->setText(url_->text());
    });
    count_ = new QLabel;
    owner_ = new QLabel;
    owner_->setTextFormat(Qt::PlainText);
    owner_->setTextInteractionFlags(Qt::TextSelectableByMouse);
    sync_ = new QLabel("TOC: — | тексты: —");
    cover_ = new QLabel("—");
    lifecycle_ = new QComboBox;
    lifecycle_->setObjectName("card_lifecycle");
    lifecycle_->addItems({"Активный", "Завершён", "Архив"});
    lifecycle_->setEnabled(false);
    info->addRow("ID проекта:", id_);
    info->addRow("Rulate:", urlRow);
    info->addRow("Глав на Rulate:", count_);
    info->addRow("Аккаунт Rulate:", owner_);
    info->addRow("Синхронизация Rulate:", sync_);
    info->addRow("Обложка:", cover_);
    info->addRow("Состояние проекта:", lifecycle_);
    auto *actions = new QHBoxLayout;
    openRulate_ = pending(actions, "Открыть Rulate");
    openRulate_->setObjectName("card_open_rulate");
    connect(openRulate_, &QPushButton::clicked, this, [this] {
        auto *window=dynamic_cast<Window*>(parentWidget());
        if (window && openRulate_->isEnabled()) window->syncWorkspaceRulate(account_,project_,false,this,true);
    });
    actions->addStretch();
    deleteProject_=pending(actions,"Удалить проект");
    deleteProject_->setObjectName("card_delete_project");
    connect(deleteProject_,&QPushButton::clicked,this,&ProjectCard::deleteProject);
    info->addRow(actions);
    top->addWidget(infoGroup, 2);
    auto *sourceGroup = new QGroupBox;
    auto *sourcesLayout = new QVBoxLayout(sourceGroup);
    auto *sourceActions = new QHBoxLayout;
    addSource_ = pending(sourceActions, "➕ Добавить источник");
    addSource_->setObjectName("card_add_source");
    connect(addSource_, &QPushButton::clicked, this, &ProjectCard::addPublicSource);
    importFile_ = pending(sourceActions, "📂 Загрузить из файла");
    importFile_->setObjectName("card_import_source_file");
    connect(importFile_, &QPushButton::clicked, this, &ProjectCard::importFile);
    loadTranslation_ = pending(sourceActions, "📥 Загрузить перевод");
    loadTranslation_->setObjectName("card_load_translation");
    connect(loadTranslation_, &QPushButton::clicked, this, [this]{exchangeChapters("ready");});
    discoverSource_=pending(sourceActions,"🔎 Из свойств книги");
    discoverSource_->setObjectName("card_discover_source");
    connect(discoverSource_,&QPushButton::clicked,this,&ProjectCard::discoverSource);
    sourceToc_=pending(sourceActions,"Собрать оглавление");
    sourceToc_->setObjectName("card_collect_source_toc");
    connect(sourceToc_,&QPushButton::clicked,this,&ProjectCard::collectSourceToc);
    sourceActions->addStretch();
    sourcesLayout->addLayout(sourceActions);
    sources_ = table("card_sources", {"Источник", "TOC", "Авто", "Source ID", "External ID"}, true, {0});
    sources_->setMinimumHeight(72);
    sources_->setMaximumHeight(120);
    sourcesLayout->addWidget(sources_);
    top->addWidget(sourceGroup, 3);
    panel->setMinimumHeight(170);
    return panel;
}

QWidget *ProjectCard::buildRulate() {
    auto *page = new QWidget;
    auto *root = column(page, 6, 6);
    auto *actions = new QHBoxLayout;
    rulateToc_=pending(actions,"🔄 Собрать оглавление");
    rulateToc_->setObjectName("card_rulate_sync_toc");
    rulateTexts_=pending(actions,"📥 Собрать тексты");
    rulateTexts_->setObjectName("card_rulate_sync_texts");
    connect(rulateToc_,&QPushButton::clicked,this,[this]{syncRulate(false);});
    connect(rulateTexts_,&QPushButton::clicked,this,[this]{syncRulate(true);});
    exportBook_=pending(actions,"📦 Экспорт книги");
    exportBook_->setObjectName("card_export_rulate_book");
    connect(exportBook_,&QPushButton::clicked,this,&ProjectCard::exportRulateBook);
    actions->addWidget(new QLabel("Стоп — в окне сбора"));
    actions->addStretch();
    link_ = pending(actions, "🔗 Связать с выбранными в «Источник»");
    link_->setObjectName("card_link_chapters");
    unlink_ = pending(actions, "Убрать связь");
    unlink_->setObjectName("card_unlink_chapters");
    root->addLayout(actions);
    auto *file = new QHBoxLayout;
    reuploadFile_=pending(file,"♻ Перевыкладка из файла");
    reuploadFile_->setObjectName("card_rulate_reupload_file");
    reuploadLinked_=pending(file,"♻ Перевыложить связанные переводы");
    reuploadLinked_->setObjectName("card_rulate_reupload_linked");
    connect(reuploadFile_,&QPushButton::clicked,this,[this]{reuploadSelected(true);});
    connect(reuploadLinked_,&QPushButton::clicked,this,[this]{reuploadSelected(false);});
    rulateAds_=pending(file,"Реклама в главах…");
    rulateAds_->setObjectName("card_rulate_ads");
    connect(rulateAds_,&QPushButton::clicked,this,[this]{maintainAds();});
    file->addStretch();
    root->addLayout(file);
    numbering_ = new QLabel("Нумерация Rulate: —");
    numbering_->setTextFormat(Qt::PlainText);
    numbering_->setTextInteractionFlags(Qt::TextSelectableByMouse);
    numbering_->setWordWrap(true);
    root->addWidget(numbering_);
    rulate_ = table("card_rulate", {"#", "Глава Rulate", "Доступ", "Собранный текст", "Источник ↔", "URL"}, false, {1, 5});
    root->addWidget(rulate_, 1);
    auto *hint = new QLabel("Зелёная глава = подтверждена как переведённая/выложенная; жёлтая = отложенная. После нашей выкладки source↔Rulate связь фиксируется автоматически; внешние главы связываются вручную.");
    hint->setWordWrap(true);
    root->addWidget(hint);
    return page;
}

QWidget *ProjectCard::buildSource() {
    auto *page = new QWidget;
    auto *root = column(page, 6, 6);
    auto *group = new QGroupBox;
    auto *layout = column(group, 0, 6);
    quality_ = new QLabel("Проверка TOC: —");
    quality_->setWordWrap(true);
    quality_->setTextFormat(Qt::PlainText);
    quality_->setTextInteractionFlags(Qt::TextSelectableByMouse);
    layout->addWidget(quality_);
    auto *exchange = new QHBoxLayout;
    exchange->addWidget(new QLabel("Обмен данными:"));
    exportSource_=pending(exchange,"📄 Экспорт исходников");
    exportSource_->setObjectName("card_export_source");
    exportTranslation_=pending(exchange,"📄 Экспорт переводов");
    exportTranslation_->setObjectName("card_export_translation");
    reimport_=pending(exchange,"📥 Реимпорт");
    reimport_->setObjectName("card_reimport_chapters");
    connect(exportSource_,&QPushButton::clicked,this,[this]{exchangeChapters("source");});
    connect(exportTranslation_,&QPushButton::clicked,this,[this]{exchangeChapters("translation");});
    connect(reimport_,&QPushButton::clicked,this,[this]{exchangeChapters("import");});
    readyImport_=pending(exchange,"Готовый перевод");
    readyImport_->setObjectName("card_import_ready");
    connect(readyImport_,&QPushButton::clicked,this,[this]{exchangeChapters("ready");});
    exchange->addStretch();
    layout->addLayout(exchange);
    toc_ = table("card_source_toc", {"#", "Глава", "Источник", "Симв.", "Перевод", "Рус. симв.", "Выкладка", "URL"}, false, {1, 7});
    layout->addWidget(toc_, 1);
    auto *parse = new QHBoxLayout;
    selection_ = new QLabel("Без выбора: будут собраны все главы");
    parse->addWidget(selection_, 1);
    auto *select = new QPushButton("Выбрать отсюда до конца");
    parse->addWidget(select);
    connect(select, &QPushButton::clicked, this, [this] {
        const int row = toc_->currentRow();
        if (!sourceLoaded_ || row < 0 || !toc_->item(row, 0)) return;
        toc_->clearSelection();
        toc_->setRangeSelected(QTableWidgetSelectionRange(row, 0, toc_->rowCount()-1, toc_->columnCount()-1), true);
    });
    collect_ = pending(parse, "Собрать текст");
    collect_->setObjectName("card_collect_source");
    manualText_ = pending(parse, "Ручной текст");
    manualText_->setObjectName("card_manual_text");
    connect(manualText_, &QPushButton::clicked, this, [this] {
        const auto rows=toc_->selectionModel()->selectedRows(0);
        if (manualText_->isEnabled() && rows.size()==1) openSourceChapter(rows.front().row(),1);
    });
    parse->addWidget(new QLabel("Стоп — в окне сбора"));
    layout->addLayout(parse);
    auto *translate = new QHBoxLayout;
    translate->addWidget(new QLabel("Перевод:"));
    translationBackend_=combo(translate, {"Gemini API", "AI Studio Web"});
    translationBackend_->setObjectName("card_translation_backend");
    connect(translationBackend_,&QComboBox::currentIndexChanged,this,[this]{updateControls();});
    translate->addStretch();
    translate_ = pending(translate, "▶ Перевести выбранные");
    translate_->setObjectName("card_translate_source");
    apiKeys_ = pending(translate, "＋ API ключи");
    apiKeys_->setObjectName("card_api_keys");
    connect(apiKeys_, &QPushButton::clicked, this, [this] {
        auto *window=dynamic_cast<Window*>(parentWidget());
        if (window && apiKeys_->isEnabled()) window->openWorkspaceKeys(this);
    });
    batchReview_ = pending(translate, "Квоты Gemini");
    batchReview_->setObjectName("card_batch_key_review");
    batchRecovery_ = pending(translate, "Восстановление Gemini");
    batchRecovery_->setObjectName("card_batch_recovery");
    if (const auto *window=dynamic_cast<Window*>(parentWidget())) {
        batchReview_->setVisible(window->batchMode());
        batchRecovery_->setVisible(window->liveBatchPilot());
    } else {
        batchReview_->hide();
        batchRecovery_->hide();
    }
    translate->addWidget(new QLabel("Стоп — в окне перевода"));
    layout->addLayout(translate);
    auto *publish = new QHBoxLayout;
    auto *publishHint = new QLabel("Выбор глав, подписка, отложка, реклама и ритм — в окне выкладки.");
    publishHint->setWordWrap(true);
    publish->addWidget(publishHint,1);
    publish_ = pending(publish, "🚀 Выложить");
    publish_->setObjectName("card_publish");
    connect(publish_, &QPushButton::clicked, this, &ProjectCard::previewPublication);
    publish->addWidget(new QLabel("Стоп — в окне выкладки"));
    layout->addLayout(publish);
    auto *timing = new QHBoxLayout;
    timing->addWidget(new QLabel("Проверка плана:"));
    timing->addStretch();
    preview_ = pending(timing, "Проверить план выкладки");
    preview_->setObjectName("card_publication_preview");
    layout->addLayout(timing);
    root->addWidget(group, 1);
    return page;
}

void ProjectCard::presentTranslationTask(qint64 account,qint64 project,const TaskSnapshot &snapshot,bool record) {
    if (account!=account_ || project!=project_ || !metrics_) return;
    metrics_->setTasks(snapshot);
    if (!record || !cardLog_ || snapshot.kind.isEmpty()) return;
    const auto severity=snapshot.state==TaskState::Held || snapshot.state==TaskState::Stopped?"warning":
        snapshot.state==TaskState::Success?"success":"info";
    auto detail=QString("Источник #%1 · %2").arg(snapshot.source).arg(snapshot.network);
    if (snapshot.done>=0 && snapshot.total>0)
        detail+=" · "+QString(snapshot.progressFormat).replace("%v",QString::number(snapshot.done))
            .replace("%m",QString::number(snapshot.total));
    const auto category=snapshot.executor.startsWith("Alice")?"Alice":
        snapshot.executor.startsWith("AI Studio")?"Задачи":"Gemini";
    cardLog_->record(severity,category,snapshot.status,detail);
}
