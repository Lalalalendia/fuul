#include "card_metrics.h"
#include <QAbstractItemView>
#include <QComboBox>
#include <QFormLayout>
#include <QGroupBox>
#include <QHeaderView>
#include <QHBoxLayout>
#include <QListView>
#include <QProgressBar>
#include <QSplitter>
#include <QStringListModel>
#include <QVBoxLayout>

namespace {
QLabel *label(const QString &text = "—", const QString &id = {}) {
    auto *w = new QLabel(text);
    w->setTextFormat(Qt::PlainText);
    w->setTextInteractionFlags(Qt::TextSelectableByMouse);
    if (!id.isEmpty()) w->setObjectName(id);
    return w;
}
QVBoxLayout *column(QWidget *w, int margin, int spacing) {
    auto *layout = new QVBoxLayout(w);
    layout->setContentsMargins(margin,margin,margin,margin);
    layout->setSpacing(spacing);
    return layout;
}
QPushButton *action(QLayout *layout,const QString &text,const QString &id,const QString &tip) {
    auto *b=new QPushButton(text);
    b->setObjectName(id);
    b->setEnabled(false);
    b->setToolTip(tip);
    layout->addWidget(b);
    return b;
}
QTableView *table(const QString &id, MetricsTable *model) {
    auto *w = new QTableView;
    w->setObjectName(id);
    w->setModel(model);
    w->setEditTriggers(QAbstractItemView::NoEditTriggers);
    w->setAlternatingRowColors(true);
    w->verticalHeader()->hide();
    return w;
}
}

QWidget *CardMetrics::buildAds() {
    auto *page = new QWidget;
    auto *root = column(page,8,10);
    auto *group = new QGroupBox("Рекламный пул проекта");
    auto *layout = column(group,10,8);
    auto *form = new QFormLayout;
    adTitle_ = new QLineEdit;
    adTitle_->setObjectName("card_ad_title");
    adTitle_->setReadOnly(true);
    adTitle_->setPlaceholderText("Не задано — использовать полное название");
    form->addRow("Короткое название для рекламы:",adTitle_);
    layout->addLayout(form);
    auto *settings = new QHBoxLayout;
    newBook_ = new QCheckBox("Тег «новая»");
    newExcluded_ = new QCheckBox("Убрать из новых книг");
    newBook_->setEnabled(false);
    newExcluded_->setEnabled(false);
    settings->addWidget(newBook_);
    settings->addWidget(newExcluded_);
    settings->addStretch();
    adBook_=action(settings,"Настроить книгу…","card_ad_edit_book",
        "Изменить рекламное название, тег новой книги и исключение только этой книги");
    adPool_=action(settings,"Настроить пул аккаунта…","card_ad_edit_pool",
        "Редактировать локальные настройки рекламного пула текущего аккаунта");
    layout->addLayout(settings);
    mode_ = label();
    mode_->setWordWrap(true);
    layout->addWidget(mode_);
    auto *poolRow = new QHBoxLayout;
    pool_ = label("—","card_ad_pool");
    poolRow->addWidget(pool_,1);
    pool_->setWordWrap(true);
    layout->addLayout(poolRow);
    mapping_ = label("Собственные рекламные блоки: mapping — | к обновлению —");
    layout->addWidget(mapping_);
    root->addWidget(group);

    auto *chapterGroup = new QGroupBox("Реклама в главах этой книги");
    auto *actions = new QHBoxLayout(chapterGroup);
    actions->setContentsMargins(10,8,10,8);
    adMaintain_=action(actions,"Добавить/обновить рекламу…","card_ad_maintain",
        "Открыть действующий план рекламы: выбранные, устаревшие, бесплатные или все главы; применение после подтверждения");
    auto *adHint=label("Режим, предпросмотр, подтверждение и остановка — в окне операции.");
    adHint->setWordWrap(true);
    actions->addWidget(adHint,1);
    actions->addStretch();
    root->addWidget(chapterGroup);
    auto *status = new QHBoxLayout;
    adStatus_ = label("Откройте вкладку для чтения данных");
    status->addWidget(adStatus_,1);
    adRefresh_=action(status,"Обновить данные","card_ad_refresh","Перечитать локальную базу, без запросов к Rulate");
    adProgress_=new QProgressBar;
    adProgress_->setRange(0,0);
    adProgress_->hide();
    status->addWidget(adProgress_,2);
    root->addLayout(status);

    auto *usageGroup = new QGroupBox("В каких проектах рекламируется эта книга");
    auto *usages = column(usageGroup,10,8);
    usage_ = label("Использований: —","card_ad_usage");
    usages->addWidget(usage_);
    adRows_ = new MetricsTable({"Проект","Rulate ID","Глав","К обновлению","Последнее обновление"},
        {"owner_title","owner_rulate_book_id","chapter_count","pending_regen","last_updated"},this);
    auto *usageTable = table("card_ad_projects",adRows_);
    usageTable->setSelectionBehavior(QAbstractItemView::SelectRows);
    usageTable->setSelectionMode(QAbstractItemView::SingleSelection);
    auto *header = usageTable->horizontalHeader();
    header->setSectionResizeMode(0,QHeaderView::Stretch);
    for (int col=1; col<5; ++col) header->setSectionResizeMode(col,QHeaderView::ResizeToContents);
    usages->addWidget(usageTable,1);
    auto *hint = label("В списке только реальные сохранённые рекламные размещения. ID главы доступен в подсказке строки.");
    hint->setWordWrap(true);
    usages->addWidget(hint);
    root->addWidget(usageGroup,1);
    return page;
}

QWidget *CardMetrics::buildStatistics() {
    auto *page = new QWidget;
    auto *root = column(page,4,8);
    auto *toolbar = new QHBoxLayout;
    scope_ = label("Статистика книги","card_statistics_scope");
    auto font = scope_->font();
    font.setBold(true);
    scope_->setFont(font);
    toolbar->addWidget(scope_);
    toolbar->addStretch();
    refresh_ = new QPushButton("↻ Обновить");
    refresh_->setObjectName("card_statistics_refresh");
    refresh_->setToolTip("Перечитать локальные сохранённые данные, без сетевых запросов");
    toolbar->addWidget(refresh_);
    root->addLayout(toolbar);
    auto *summary = new QSplitter(Qt::Horizontal);
    summary->setChildrenCollapsible(false);
    auto group = [this,summary](const QString &title, const QList<QPair<QString,QString>> &fields) {
        auto *box = new QGroupBox(title);
        auto *form = new QFormLayout(box);
        for (const auto &field : fields) {
            auto *value = label("—","card_stat_"+field.first);
            if (field.first == "last_error") value->setWordWrap(true);
            values_.insert(field.first,value);
            form->addRow(field.second,value);
        }
        summary->addWidget(box);
    };
    group("Rulate",{{"income_today","Доход сегодня:"},{"income_7d","Доход 7 дней:"},
        {"income_30d","Доход 30 дней:"},{"income_all","Доход всего:"},{"views_30d","Просмотры 30 дней:"},
        {"bookmarks_total","Закладки всего:"},{"purchases_30d","Покупки 30 дней:"},{"subscriptions_30d","Подписки 30 дней:"}});
    group("API и публикация",{{"api_requests","API запросов:"},{"api_total_tokens","API токенов:"},
        {"rulate_chapters","Глав на Rulate:"},{"delayed_chapters","Отложено глав:"},{"last_stat_date","Последняя дата статистики:"},
        {"last_synced_at","Последняя синхронизация:"},{"last_error","Ошибка синхронизации:"}});
    summary->setStretchFactor(0,1);
    summary->setStretchFactor(1,1);
    root->addWidget(summary);

    auto *details = new QTabWidget;
    details->setObjectName("card_statistics_tabs");
    root->addWidget(details,1);
    dailyRows_ = new MetricsTable({"Дата","Просмотры","Лайки","Спасибо","Закладки","Доход","Поддержка автора","Покупки","Подписки","Аудио"},
        {"stat_date","views","likes","thanks","bookmarks","income","author_support","purchases","subscriptions","audio"},this);
    auto *daily = table("card_statistics_daily",dailyRows_);
    auto *header = daily->horizontalHeader();
    header->setSectionResizeMode(QHeaderView::Interactive);
    header->resizeSection(0,105);
    for (int col=1; col<10; ++col) header->resizeSection(col,95);
    details->addTab(daily,"По дням");

    auto *bookmarksPage = new QWidget;
    auto *bookmarksRoot = column(bookmarksPage,0,6);
    auto *hint = label("Накопительный итог считается по сохранённой дневной истории: к каждому дню прибавляется число новых закладок за этот день.");
    hint->setWordWrap(true);
    bookmarksRoot->addWidget(hint);
    auto *split = new QSplitter(Qt::Horizontal);
    split->setChildrenCollapsible(false);
    chart_ = new BookmarkChart;
    chart_->setObjectName("card_bookmark_chart");
    split->addWidget(chart_);
    bookmarkRows_ = new MetricsTable({"Дата","+ закладок","Всего закладок"},{"stat_date","bookmarks_new","bookmarks_total"},this,true);
    auto *bookmark = table("card_statistics_bookmarks",bookmarkRows_);
    bookmark->horizontalHeader()->setSectionResizeMode(0,QHeaderView::Stretch);
    for (int col=1; col<3; ++col) bookmark->horizontalHeader()->setSectionResizeMode(col,QHeaderView::ResizeToContents);
    split->addWidget(bookmark);
    split->setStretchFactor(0,3);
    split->setStretchFactor(1,1);
    bookmarksRoot->addWidget(split,1);
    details->addTab(bookmarksPage,"Закладки накопительно");
    statsStatus_ = label("Откройте вкладку, чтобы загрузить статистику книги","card_statistics_status");
    root->addWidget(statsStatus_);
    return page;
}

QWidget *CardMetrics::buildTasks() {
    auto *page = new QWidget;
    auto *root = column(page,8,8);
    auto *toolbar = new QHBoxLayout;
    taskFilter_ = new QComboBox;
    taskFilter_->setObjectName("card_tasks_filter");
    taskFilter_->addItems({"Все задачи","Ожидание","В работе","Успешно","Требуют проверки","Остановлено","Глоссарий","Перевод"});
    taskFilter_->setEnabled(false);
    toolbar->addWidget(taskFilter_);
    taskStatus_=label("Нет заданий в текущем сеансе","card_tasks_status");
    taskStatus_->setWordWrap(true);
    toolbar->addWidget(taskStatus_,1);
    root->addLayout(toolbar);
    auto *tasks = new QListView;
    tasks->setObjectName("card_tasks_list");
    taskRows_=new QStringListModel(tasks);
    tasks->setModel(taskRows_);
    tasks->setViewMode(QListView::IconMode);
    tasks->setFlow(QListView::LeftToRight);
    tasks->setWrapping(true);
    tasks->setResizeMode(QListView::Adjust);
    tasks->setMovement(QListView::Static);
    tasks->setEditTriggers(QAbstractItemView::NoEditTriggers);
    root->addWidget(tasks,1);
    taskExecutor_=label("Gemini Translator: состояние не проверено","card_tasks_executor");
    taskNetwork_=label("Сеть: не проверялась","card_tasks_network");
    taskNetwork_->setWordWrap(true);
    root->addWidget(taskExecutor_);
    root->addWidget(taskNetwork_);
    taskProgress_=new QProgressBar;
    taskProgress_->setObjectName("card_tasks_progress");
    taskProgress_->hide();
    root->addWidget(taskProgress_);
    root->addWidget(label("Последнее задание проекта в текущем сеансе. Состояние сети — только по событиям исполнителя."));
    connect(taskFilter_,qOverload<int>(&QComboBox::currentIndexChanged),this,[this]{renderTasks();});
    return page;
}
