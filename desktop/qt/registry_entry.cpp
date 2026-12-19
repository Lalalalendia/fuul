#include "window.h"
#include <QDialogButtonBox>
#include <QFormLayout>
#include <QLineEdit>
#include <QMessageBox>
#include <QSpinBox>

namespace {
QLineEdit *field(QFormLayout &form, const QString &label, const QString &name,
                 int limit, const QString &hint = {}) {
    auto *edit = new QLineEdit;
    edit->setObjectName(name);
    edit->setMaxLength(limit);
    edit->setPlaceholderText(hint);
    form.addRow(label, edit);
    return edit;
}

void buttons(QDialog &dialog, QFormLayout &form) {
    auto *box = new QDialogButtonBox(QDialogButtonBox::Ok | QDialogButtonBox::Cancel);
    box->setObjectName("registry_buttons");
    box->button(QDialogButtonBox::Ok)->setText("Добавить");
    QObject::connect(box, &QDialogButtonBox::accepted, &dialog, &QDialog::accept);
    QObject::connect(box, &QDialogButtonBox::rejected, &dialog, &QDialog::reject);
    form.addRow(box);
}
}

void Window::enableWorkspaceRegistry() {
    workspaceRegistry_ = true;
    configureWorkspacePublication();
    connect(buttons_.value("add_button"), &QPushButton::clicked, this, &Window::registerAccount);
    connect(buttons_.value("authorize_button"), &QPushButton::clicked, this, &Window::authorizeRulate);
    buttons_.value("ads_settings_button")->show();
    connect(buttons_.value("ads_settings_button"), &QPushButton::clicked, this, &Window::openWorkspaceAdSettings);
    connect(buttons_.value("add_project_button"), &QPushButton::clicked, this, &Window::registerProject);
    connect(buttons_.value("settings_button"), &QPushButton::clicked, this, [this]{openWorkspaceKeys();});
    connect(buttons_.value("boosty_button"), &QPushButton::clicked, this, &Window::openWorkspaceBoosty);
    buttons_.value("erolate_button")->show();
    connect(buttons_.value("erolate_button"), &QPushButton::clicked, this, &Window::openWorkspaceErolate);
    connect(buttons_.value("auto_mode_button"), &QPushButton::clicked, this, &Window::openWorkspaceAutomation);
    connect(buttons_.value("auto_log_button"), &QPushButton::clicked, this, &Window::openWorkspaceAutomationLog);
    connect(buttons_.value("bulk_rulate_chapters_button"),&QPushButton::clicked,this,[this]{bulkRulate(true,false,false);});
    connect(buttons_.value("bulk_rulate_metadata_button"),&QPushButton::clicked,this,[this]{bulkRulate(false,false,false);});
    connect(buttons_.value("sources_button"),&QPushButton::clicked,this,[this]{bulkRulate(false,true,true);});
    buttons_.value("bulk_rulate_stop_button")->hide(); // Each running modal worker provides Stop.
    connect(buttons_.value("statistics_button"),&QPushButton::clicked,this,&Window::openAccountStatistics);
    connect(buttons_.value("export_account_metadata_button"),&QPushButton::clicked,this,&Window::exportAccountMetadata);
    connect(buttons_.value("books_button"),&QPushButton::clicked,this,[this]{importRulateAccountBooks(false);});
    connect(buttons_.value("full_sync_button"),&QPushButton::clicked,this,[this]{importRulateAccountBooks(true);});
    connect(buttons_.value("sync_button"),&QPushButton::clicked,this,[this]{bulkRulate(false,false,false,true);});
    connect(buttons_.value("delete_selected_projects_button"),&QPushButton::clicked,this,&Window::deleteSelectedProjects);
    connect(buttons_.value("bulk_ads_button"),&QPushButton::clicked,this,&Window::bulkWorkspaceAds);
    buttons_.value("bulk_ads_stop_button")->hide(); // The actual job has cooperative Stop.
    configureSourceMonitor();
    updateRegistryActions();
}

void Window::updateRegistryActions() {
    if (!workspaceRegistry_) return;
    updateSourceMonitorAction();
    updateBookCatalogActions();
    updateLinkedNetworkActions();
    const bool ready = loaded() && fixtureWritable() && projects_->isEnabled();
    const auto owners = accounts_->selectionModel()->selectedRows(0);
    const bool owner = owners.size() == 1 && owners.front().data(Qt::UserRole).toLongLong() > 0;
    const auto selectedRows=projects_->selectionModel()->selectedRows(0);
    buttons_.value("delete_selected_projects_button")->setEnabled(ready && owner && !selectedRows.isEmpty() && selectedRows.size()<=512);
    buttons_.value("delete_selected_projects_button")->setToolTip("Удалить выделенные локальные проекты одной транзакцией после одной проверенной резервной копии");
    bool selected=false,visible=false;
    for (const auto &row:projects_->selectionModel()->selectedRows(0))
        selected |= row.data(Qt::UserRole+1).toBool();
    for (int i=0;i<projectModel_->rowCount();++i)
        visible |= projectModel_->index(i,0).data(Qt::UserRole+1).toBool();
    const bool report=loaded() && owner && collectionIdle() && projects_->isEnabled();
    buttons_.value("statistics_button")->setEnabled(report);
    buttons_.value("statistics_button")->setToolTip("Сохранённая статистика всех книг аккаунта независимо от фильтра");
    buttons_.value("export_account_metadata_button")->setEnabled(report);
    buttons_.value("export_account_metadata_button")->setToolTip("JSON всех книг и оглавлений аккаунта без текстов глав и настроек входа");
    const bool remote=ready && owner && workspacePublicationMode() && !fixtureMode_;
    buttons_.value("books_button")->setEnabled(remote);
    buttons_.value("books_button")->setToolTip("Добавить новые книги из статистики аккаунта, не меняя существующие проекты");
    buttons_.value("full_sync_button")->setEnabled(remote);
    buttons_.value("full_sync_button")->setToolTip("Книги, оглавления Rulate, ссылки, TOC поддерживаемых оригиналов и статистика.");
    buttons_.value("sync_button")->setEnabled(remote);
    buttons_.value("sync_button")->setToolTip("Сверить оглавления и метаданные всех книг аккаунта независимо от фильтра");
    buttons_.value("bulk_ads_button")->setEnabled(remote && selected && selectedRows.size()<=128);
    buttons_.value("bulk_ads_button")->setToolTip("Выбрать до четырёх рекламируемых книг и разместить в первой или последней главе выделенных проектов");
    buttons_.value("bulk_rulate_chapters_button")->setEnabled(remote && selected);
    buttons_.value("bulk_rulate_metadata_button")->setEnabled(remote && selected);
    buttons_.value("sources_button")->setEnabled(remote && visible);
    buttons_.value("bulk_rulate_chapters_button")->setToolTip("Собрать недостающие тексты выделенных книг; остановка в окне операции");
    buttons_.value("bulk_rulate_metadata_button")->setToolTip("Обновить полное оглавление и доступные жанры/теги выделенных книг");
    buttons_.value("sources_button")->setToolTip("Найти оригиналы в свойствах всех книг текущего фильтра выбранного аккаунта");
    buttons_.value("auto_mode_button")->setEnabled(owner && (ready || (loaded() && autoBatchRecoveryOnly())));
    buttons_.value("auto_log_button")->setEnabled(loaded() && owner && !collectionActive_ && !draining_);
    buttons_.value("erolate_button")->setEnabled(ready && owner);
    buttons_.value("erolate_button")->setToolTip("Локальные аккаунты Erolate, каталог и сопоставления выбранного аккаунта Rulate");
    buttons_.value("boosty_button")->setEnabled(ready);
    buttons_.value("boosty_button")->setToolTip("Аккаунты Boosty, отдельные профили и уровни подписки");
    buttons_.value("settings_button")->setEnabled(ready);
    buttons_.value("settings_button")->setToolTip("Настройки Gemini: сохранённые API-ключи и локальный журнал квот");
    buttons_.value("add_button")->setEnabled(ready);
    buttons_.value("add_button")->setToolTip("Добавить локальную запись аккаунта Rulate");
    buttons_.value("authorize_button")->setEnabled(ready && owners.size() == 1
        && owners.front().data(Qt::UserRole).toLongLong() > 0);
    buttons_.value("authorize_button")->setToolTip("Вход в выбранный аккаунт Rulate через отдельный Chrome-профиль");
    buttons_.value("ads_settings_button")->setEnabled(ready && owners.size()==1
        && owners.front().data(Qt::UserRole).toLongLong()>0);
    buttons_.value("ads_settings_button")->setToolTip("Пул рекламы, новые книги и исключения выбранного аккаунта");
    buttons_.value("add_project_button")->setEnabled(ready && owners.size() == 1
        && owners.front().data(Qt::UserRole).toLongLong() > 0);
    buttons_.value("add_project_button")->setToolTip("Добавить книгу вручную в выбранный аккаунт");
}

void Window::registerAccount() {
    if (!workspaceRegistry_ || !loaded() || !fixtureWritable()) return;
    QDialog dialog(this);
    dialog.setObjectName("local_account_dialog");
    dialog.setWindowTitle("Добавить аккаунт Rulate");
    dialog.resize(560, 220);
    QFormLayout form(&dialog);
    auto *url = field(form, "Ссылка на профиль:", "registry_url", 2048,
                      "https://tl.rulate.ru/users/6578");
    auto *login = field(form, "Ник:", "registry_login", 100);
    auto *agent = field(form, "User-Agent (необязательно):", "registry_agent", 1024);
    auto *hint = new QLabel("Создаётся локальная запись. Для входа используйте кнопку браузера; пароль в FUUL не вводится.");
    hint->setWordWrap(true);
    form.addRow(hint);
    buttons(dialog, form);
    if (dialog.exec() != QDialog::Accepted) return;
    submitRegistry({{"op", "create_account"}, {"url", url->text()},
                    {"login", login->text()}, {"agent", agent->text()}});
}

void Window::registerProject() {
    if (!workspaceRegistry_ || !loaded() || !fixtureWritable()) return;
    const auto owners = accounts_->selectionModel()->selectedRows(0);
    if (owners.size() != 1) return;
    const auto account = owners.front().data(Qt::UserRole).toLongLong();
    if (account <= 0) return;
    QDialog dialog(this);
    dialog.setObjectName("local_project_dialog");
    dialog.setWindowTitle("Добавить проект");
    dialog.resize(620, 240);
    QFormLayout form(&dialog);
    form.addRow("Аккаунт Rulate:", new QLabel(accountModel_->index(owners.front().row(), 1).data().toString()));
    auto *url = field(form, "Книга Rulate:", "registry_url", 2048,
                      "https://tl.rulate.ru/book/150269");
    auto *title = field(form, "Название:", "registry_title", 500);
    auto *count = new QSpinBox;
    count->setObjectName("registry_count");
    count->setRange(0, 1000000);
    form.addRow("Глав на Rulate:", count);
    auto *hint = new QLabel("Предварительная версия: название и число глав указываются вручную; сайт не запрашивается.");
    hint->setWordWrap(true);
    form.addRow(hint);
    buttons(dialog, form);
    if (dialog.exec() != QDialog::Accepted) return;
    const auto current = accounts_->selectionModel()->selectedRows(0);
    if (current.size() != 1 || current.front().data(Qt::UserRole).toLongLong() != account) return;
    submitRegistry({{"op", "create_project"}, {"account", QJsonValue(account)},
                    {"url", url->text()}, {"title", title->text()}, {"count", count->value()}});
}

void Window::submitRegistry(QJsonObject request) {
    if (!workspaceRegistry_ || !loaded() || !fixtureWritable() || !projects_->isEnabled()) return;
    registryOperation_ = request["op"].toString();
    ++epoch_;
    accounts_->setEnabled(false);
    projects_->setEnabled(false);
    for (auto *filter : {active_, completed_, archive_}) filter->setEnabled(false);
    updateRegistryActions();
    status_->setText("Сохранение локальной записи…");
    send(request);
}

bool Window::registryReply(const QJsonObject &message) {
    const auto op = message["op"].toString();
    if (op == "workspace_keys") {
        if (registryOperation_ != op || message["epoch"].toInt(-1) != epoch_) {
            failure();
            return true;
        }
        workspaceKeysReply_ = message["ok"].toBool() ? message["value"].toObject() : QJsonObject{};
        registryOperation_.clear();
        updateRegistryActions();
        return true;
    }
    if (op=="catalog_stage" || op=="catalog_bind" || op=="catalog_toc" || op=="catalog_account") {
        if (registryOperation_!=op || message["epoch"].toInt(-1)!=epoch_) {
            failure();
            return true;
        }
        registryOperation_.clear();
        accounts_->setEnabled(!draining_);
        projects_->setEnabled(!draining_);
        for (auto *filter:{active_,completed_,archive_}) filter->setEnabled(!draining_);
        const auto value=message["value"].toObject();
        if (!message["ok"].toBool() || !value["saved"].toBool() || value["changed"].toInteger(-1)<0) {
            catalogStatus_->setText(op=="catalog_bind"?
                "Привязка отклонена. Проверьте владельца, ссылку, существующие связи и незавершённые операции.":
                op=="catalog_toc"?"Оглавление не подключено. Проверьте явную привязку, источник и неизменность старых глав.":
                op=="catalog_account"?"Аккаунт не изменён. Проверьте право доступа, платные кампании и незавершённые операции.":
                "Этап не сохранён. Обновите каталог и проверьте незавершённые операции.");
            updateRegistryActions();
            return true;
        }
        catalogAttempted_=false;
        catalogLoaded_=false;
        const auto owners=accounts_->selectionModel()->selectedRows(0);
        registryAccount_=(op=="catalog_bind" || op=="catalog_toc" || op=="catalog_account")?value["account"].toInteger(-1):
            owners.size()==1?owners.front().data(Qt::UserRole).toLongLong():-1;
        busy_=true;
        updateCounters();
        send({{"op","accounts"}});
        return true;
    }
    if (op != "create_account" && op != "create_project") return false;
    if (registryOperation_ != op || message["epoch"].toInt(-1) != epoch_) {
        failure();
        return true;
    }
    registryOperation_.clear();
    accounts_->setEnabled(!draining_);
    for (auto *filter : {active_, completed_, archive_}) filter->setEnabled(!draining_);
    const auto value = message["value"].toObject();
    if (!message["ok"].toBool() || !value["saved"].toBool()
        || value["account"].toInteger() <= 0 || value["id"].toInteger() <= 0) {
        projects_->setEnabled(!draining_);
        status_->setText("Не сохранено: проверьте ссылку и поля. Дубликаты запрещены.");
        updateRegistryActions();
        return true;
    }
    registryAccount_ = value["account"].toInteger();
    busy_ = true;
    updateRegistryActions();
    status_->setText("Сохранено — перечитывание данных…");
    send({{"op", "accounts"}});
    return true;
}

void Window::deleteSelectedProjects() {
    if (!buttons_.value("delete_selected_projects_button")->isEnabled()) return;
    const auto owners=accounts_->selectionModel()->selectedRows(0);
    if (owners.size()!=1) return;
    const auto account=owners.front().data(Qt::UserRole).toLongLong();
    const auto selected=projects_->selectionModel()->selectedRows(0);
    QJsonArray ids;
    for (const auto &row:selected) {
        const auto id=row.data(Qt::UserRole).toLongLong();
        if (id<=0 || ids.contains(QJsonValue(id))) return;
        ids.append(QJsonValue(id));
    }
    if (account<=0 || ids.isEmpty() || ids.size()>512) return;
    if (QMessageBox::question(this,"Удалить выбранные проекты",
        QString("Удалить %1 локальных проектов вместе с их локальными переводами и привязками? "
                "Будет создана одна проверенная резервная копия, затем удаление всей группы. "
                "Книги на Rulate, Boosty и исходные каталоги не удаляются.").arg(ids.size()),
        QMessageBox::Yes|QMessageBox::No,QMessageBox::No)!=QMessageBox::Yes) return;
    const auto finish=[this, count=ids.size()](bool saved) {
        accounts_->setEnabled(!draining_);
        projects_->setEnabled(!draining_);
        for (auto *filter:{active_,completed_,archive_}) filter->setEnabled(!draining_);
        status_->setText(saved?QString("Удалено локальных проектов: %1").arg(count):
            QString("Удаление отклонено: проверьте резервную копию и незавершённые операции."));
        updateCounters();
    };
    if (!saveProjectControl({{"op","project_delete"},{"account",QJsonValue(account)},
        {"id",ids.at(0)},{"source",0},{"ids",ids},{"consent","DELETE_LOCAL_PROJECT_BATCH"}},finish)) {
        finish(false);
        return;
    }
    accounts_->setEnabled(false);
    projects_->setEnabled(false);
    for (auto *filter:{active_,completed_,archive_}) filter->setEnabled(false);
    status_->setText("Проверка резервной копии и удаление выбранных проектов…");
    updateCounters();
}
