#include "window.h"
#include <QHeaderView>
#include <QHBoxLayout>
#include <QSplitter>
#include <QStyle>
#include <QVBoxLayout>
#include <functional>

namespace {
// The account registry is small. Measure all status labels, even if the
// table was populated while the Accounts tab was hidden. Keep ResizeToContents
// and the stretching login column; do not hard-code Windows pixel widths.
class AccountTableView final : public QTableView {
protected:
    int sizeHintForColumn(int column) const override {
        int width = QTableView::sizeHintForColumn(column);
        if (column != 3 || !model()) return width;
        const int margin = style()->pixelMetric(QStyle::PM_FocusFrameHMargin, nullptr, this) + 1;
        for (int row = 0; row < model()->rowCount(); ++row) {
            const auto label = model()->index(row, column).data().toString();
            width = qMax(width, fontMetrics().horizontalAdvance(label) + 2 * margin + (showGrid() ? 1 : 0));
        }
        return width;
    }
};

class ProjectModel final : public QStandardItemModel {
public:
    using QStandardItemModel::QStandardItemModel;
    std::function<void(int, Qt::SortOrder)> requestSort;
    void sort(int column, Qt::SortOrder order) override {
        if (requestSort) requestSort(column, order);
    }
};

QVBoxLayout *column(QWidget *parent, int margin, int spacing) {
    auto *layout = new QVBoxLayout(parent);
    layout->setContentsMargins(margin, margin, margin, margin);
    layout->setSpacing(spacing);
    return layout;
}

QLabel *bold(const QString &text) {
    auto *label = new QLabel(text);
    auto font = label->font();
    font.setBold(true);
    label->setFont(font);
    return label;
}

QTableView *table(const QString &id, QStandardItemModel *&model,
                  const QStringList &headers, QAbstractItemView::SelectionMode selection) {
    QTableView *view = selection == QAbstractItemView::ExtendedSelection
        ? new QTableView : new AccountTableView;
    view->setObjectName(id);
    if (selection == QAbstractItemView::ExtendedSelection)
        model = new ProjectModel(0, headers.size(), view);
    else
        model = new QStandardItemModel(0, headers.size(), view);
    model->setHorizontalHeaderLabels(headers);
    view->setModel(model);
    view->setSelectionBehavior(QAbstractItemView::SelectRows);
    view->setSelectionMode(selection);
    view->setEditTriggers(QAbstractItemView::NoEditTriggers);
    view->setAlternatingRowColors(true);
    view->setWordWrap(false);
    view->verticalHeader()->hide();
    auto *header = view->horizontalHeader();
    header->setSectionResizeMode(QHeaderView::ResizeToContents);
    header->setSectionResizeMode(1, QHeaderView::Stretch);
    return view;
}
}

QPushButton *Window::button(const QString &id, const QString &label, QLayout *layout) {
    auto *widget = new QPushButton(label);
    widget->setObjectName(id);
    // No dummy action or destructive stub. Restore real enablement only when
    // the corresponding Rust command is integrated and accepted.
    widget->setEnabled(false);
    widget->setToolTip("Действие ещё не подключено в нативной сборке");
    buttons_.insert(id, widget);
    layout->addWidget(widget);
    return widget;
}

QWidget *Window::buildAccounts() {
    auto *panel = new QWidget;
    panel->setObjectName("accounts_widget");
    panel->setMinimumWidth(260);
    panel->setMaximumWidth(420);
    auto *root = column(panel, 4, 6);
    root->addWidget(bold("Аккаунты Rulate"));
    auto *actions = new QHBoxLayout;
    button("add_button", "➕", actions);
    button("authorize_button", "🌐", actions);
    button("ads_settings_button", "Реклама", actions)->hide();
    button("sync_button", "🔄", actions);
    button("books_button", "📚", actions);
    button("sources_button", "🔗", actions);
    button("source_toc_button", "📖", actions);
    button("full_sync_button", "⚡", actions);
    button("delete_button", "🗑️", actions);
    actions->addStretch(1);
    root->addLayout(actions);
    accounts_ = table("accounts_table", accountModel_, {"ID", "Логин", "Проектов", "Статус"},
                      QAbstractItemView::SingleSelection);
    accounts_->horizontalHeader()->setSectionResizeMode(0, QHeaderView::Interactive);
    accounts_->setColumnHidden(0, true);
    root->addWidget(accounts_, 1);
    return panel;
}

QWidget *Window::buildProjects() {
    auto *panel = new QWidget;
    auto *root = column(panel, 4, 8);
    auto *toolbar = new QHBoxLayout;
    context_ = bold("Выберите аккаунт");
    context_->setObjectName("projects_context_label");
    toolbar->addWidget(context_);
    toolbar->addWidget(new QLabel("Показывать:"));
    active_ = new QCheckBox("Активные");
    completed_ = new QCheckBox("Завершённые");
    archive_ = new QCheckBox("Архив");
    active_->setObjectName("project_filter_active");
    completed_->setObjectName("project_filter_completed");
    archive_->setObjectName("project_filter_archive");
    for (auto *filter : {active_, completed_, archive_}) {
        filter->setChecked(true);
        toolbar->addWidget(filter);
    }
    toolbar->addStretch(1);
    button("claim_legacy_project_button", "⚠ Привязать старый проект…", toolbar)->hide();
    button("auto_mode_button", "🤖 Авторежим", toolbar);
    button("auto_log_button", "📜 Автолог", toolbar);
    button("source_monitor_button", "Мониторинг", toolbar)->hide();
    button("statistics_button", "📊 Статистика", toolbar);
    button("boosty_button", "Boosty", toolbar);
    button("erolate_button", "Erolate", toolbar)->hide();
    button("settings_button", "⚙", toolbar)->setFixedWidth(38);
    button("delete_selected_projects_button", "🗑 Удалить", toolbar);
    button("add_project_button", "➕ Добавить проект", toolbar);
    root->addLayout(toolbar);

    auto *bulk = new QHBoxLayout;
    bulk->addWidget(new QLabel("Выделенные книги:"));
    button("bulk_rulate_chapters_button", "Собрать главы (0)", bulk);
    button("bulk_rulate_metadata_button", "Собрать жанры и теги (0)", bulk);
    button("bulk_rulate_stop_button", "Остановить сбор", bulk);
    button("bulk_ads_button", "Реклама (0)", bulk);
    button("bulk_ads_stop_button", "Стоп рекламы", bulk);
    bulk->addStretch(1);
    button("export_account_metadata_button", "Экспорт метаданных", bulk);
    root->addLayout(bulk);
    projects_ = table("projects_table", projectModel_,
                      {"ID", "Книга", "Обложка", "Глав", "ID на Rulate", "Источник",
                       "Переведено", "Запас", "Готовность", "Закладки"},
                      QAbstractItemView::ExtendedSelection);
    auto *header = projects_->horizontalHeader();
    header->setResizeContentsPrecision(32);
    header->setSortIndicator(4, Qt::DescendingOrder);
    header->setSortIndicatorClearable(true);
    projects_->setSortingEnabled(true);
    static_cast<ProjectModel*>(projectModel_)->requestSort = [this](int column, Qt::SortOrder order) {
        sortProjects(column, order);
    };
    projects_->setContextMenuPolicy(Qt::CustomContextMenu);
    connect(projects_, &QWidget::customContextMenuRequested, this, &Window::projectMenu);
    root->addWidget(projects_, 1);
    return panel;
}

void Window::build() {
    setWindowTitle("Full Cycle App");
    resize(1060, 720);
    auto *central = new QWidget(this);
    auto *root = column(central, 8, 8);
    tabs_ = new QTabWidget;
    tabs_->setObjectName("main_tabs");
    root->addWidget(tabs_, 1);
    const auto pending = [](const QString &title) {
        auto *page = new QWidget;
        auto *layout = new QVBoxLayout(page);
        auto *label = new QLabel(title + " — интерфейс ещё не перенесён");
        label->setAlignment(Qt::AlignCenter);
        layout->addWidget(label, 1);
        return page;
    };
    tabs_->addTab(pending("Книги"), "Книги");
    auto *accountTab = new QWidget;
    auto *accountRoot = column(accountTab, 4, 8);
    auto *split = new QSplitter(Qt::Horizontal);
    split->setObjectName("main_splitter");
    split->addWidget(buildAccounts());
    split->addWidget(buildProjects());
    split->setStretchFactor(0, 2);
    split->setStretchFactor(1, 7);
    accountRoot->addWidget(split, 1);
    tabs_->addTab(accountTab, "Аккаунты + проекты");
    tabs_->addTab(pending("Erolate"), "Erolate");
    tabs_->addTab(pending("Сеть переводов"), "Сеть переводов");

    auto *bottom = new QHBoxLayout;
    status_ = new QLabel("Загрузка…");
    status_->setObjectName("status");
    progress_ = new QProgressBar;
    progress_->setObjectName("progress");
    progress_->setRange(0, 100);
    progress_->setValue(0);
    progress_->setFixedWidth(220);
    progress_->hide();
    bottom->addWidget(status_, 1);
    bottom->addWidget(progress_);
    root->addLayout(bottom);
    setCentralWidget(central);
}
