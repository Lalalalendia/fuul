#include "window.h"
#include "project_card.h"
#include <QDate>
#include <QCoreApplication>
#include <QDir>
#include <QFileInfo>
#include <QJsonDocument>
#include <QJsonArray>
#include <QSignalBlocker>
#include <QMenu>
#include <utility>

Window::Window(const QString &backend, const QString &database, bool fixtureMode,bool managedProfile,bool liveProfile)
    : fixtureMode_(fixtureMode),managedProfile_(managedProfile) {
    build();
    connectView();
    connect(&backend_, &QProcess::started, this, [this] { send({{"op", "accounts"}}); });
    connect(&backend_, &QProcess::readyReadStandardOutput, this, &Window::receive);
    connect(&backend_, &QProcess::readyReadStandardError, this, [this] {
        backend_.readAllStandardError(); // Do not display or persist untrusted errors.
    });
    connect(&backend_, &QProcess::errorOccurred, this, [this](QProcess::ProcessError) { failure(); });
    connect(&backend_, qOverload<int, QProcess::ExitStatus>(&QProcess::finished),
            this, [this](int, QProcess::ExitStatus) { if (!readerClosing_) failure(); });
    connect(&poll_, &QTimer::timeout, this, [this] {
        if (busy_ && !pollPending_ && !failed_) {
            pollPending_ = true;
            send({{"op", "poll"}});
        }
    });
    poll_.start(80);
    backend_.setProgram(backend);
    QStringList args{database};
    if (fixtureMode_) args << "--fixture-write";
    if (managedProfile_) args << (liveProfile ? "--managed-live-profile" : "--managed-disposable-profile");
    backend_.setArguments(args);
    backend_.start();
}

Window::~Window() {
    monitorTimer_.stop();
    disconnect(&monitorWorker_, nullptr, this, nullptr);
    if (monitorWorker_.state()!=QProcess::NotRunning) {
        monitorWorker_.closeWriteChannel();
        monitorWorker_.waitForFinished(-1);
    }
    poll_.stop();
    disconnect(&backend_, nullptr, this, nullptr);
    backend_.closeWriteChannel();
    // EOF joins the reader and closes the fixture-only SQLite session. Allow
    // the transaction busy timeout before killing a hung disposable candidate.
    // Never use this shutdown fallback for production publication workers.
    if (backend_.state()!=QProcess::NotRunning && managedProfile_) {
        // The managed bridge can own an in-flight local mutation. Never kill it
        // merely because a graceful EOF is slower than the laboratory timeout.
        backend_.waitForFinished(-1);
    } else if (backend_.state()!=QProcess::NotRunning
               && !backend_.waitForFinished(fixtureMode_ ? 8000 : 3000)) {
        backend_.kill();
        backend_.waitForFinished(3000);
    }
}

void Window::connectView() {
    connect(accounts_->selectionModel(), &QItemSelectionModel::selectionChanged,
            this, [this] { choose(); });
    for (auto *filter : {active_, completed_, archive_}) {
        connect(filter, &QCheckBox::toggled, this, [this] { setFilters(); });
    }
    connect(projects_->selectionModel(), &QItemSelectionModel::selectionChanged,
            this, [this] { selectIds(); });
    connect(projects_, &QTableView::doubleClicked, this, [this](const QModelIndex &index) {
        if (!loaded() || !projects_->isEnabled() || !index.isValid()) return;
        const auto owners = accounts_->selectionModel()->selectedRows(0);
        if (owners.size() != 1) return;
        const auto id = index.data(Qt::UserRole).toLongLong();
        if (id <= 0) return;
        auto *card = new ProjectCard(backend_.program(), backend_.arguments().front(),
                                     owners.front().data(Qt::UserRole).toLongLong(), id, this);
        card->setAttribute(Qt::WA_DeleteOnClose);
        card->open();
    });
}

void Window::send(QJsonObject message) {
    if (failed_ || readerClosing_ || backend_.state() != QProcess::Running) {
        return;
    }
    message["epoch"] = epoch_;
    message["today"] = QDate::currentDate().toString(Qt::ISODate);
    auto bytes = QJsonDocument(message).toJson(QJsonDocument::Compact) + '\n';
    if (backend_.write(bytes) != bytes.size()) {
        failure();
    }
}

void Window::receive() {
    constexpr qint64 maxReply = 64 * 1024 * 1024;
    while (backend_.canReadLine() && !failed_) {
        auto line = backend_.readLine(maxReply);
        QJsonParseError error;
        auto doc = QJsonDocument::fromJson(line, &error);
        if (!line.endsWith('\n') || error.error != QJsonParseError::NoError || !doc.isObject()) {
            failure();
            return;
        }
        reply(doc.object());
    }
    if (backend_.bytesAvailable() >= maxReply) {
        failure();
    }
}

void Window::reply(const QJsonObject &message) {
    const auto operation = message["op"].toString();
    if (registryReply(message)) return;
    if (operation == "pin") pinPending_=false;
    if (operation == "poll") {
        pollPending_ = false;
    }
    const bool projectControl = operation == "project_lifecycle" ||
        operation == "chapter_link" || operation == "chapter_unlink" || operation == "glossary_edit" || operation == "file_import"
        || operation == "source_monitor_flag" || operation == "source_add" || operation == "project_delete";
    if (operation == "source_edit" || operation == "translation_edit" || projectControl) {
        if (!sourceEditDone_) return;
        auto done = std::move(sourceEditDone_);
        sourceEditDone_ = {};
        const auto result = message["value"].toObject();
        const bool saved = message["epoch"].toInt(-1) == epoch_ && message["ok"].toBool() &&
            operation == sourceEditRequest_["op"].toString() &&
            result["saved"].toBool() && result["project_id"] == sourceEditRequest_["id"] &&
            result["source"] == sourceEditRequest_["source"] &&
            (projectControl || result["chapter"] == sourceEditRequest_["chapter"]);
        sourceEditRequest_ = {};
        done(saved);
        // Keep the main table authoritative when lifecycle filters move a row.
        // The flag changes only the card source row. Starting a concurrent
        // account reload here can disable the card during its own readback.
        if (saved && operation=="project_delete") {
            const auto owners=accounts_->selectionModel()->selectedRows(0);
            registryAccount_=owners.size()==1?owners.front().data(Qt::UserRole).toLongLong():-1;
            busy_=true;
            updateCounters();
            send({{"op","accounts"}});
        } else if (saved && (operation == "project_lifecycle" || operation == "file_import")) choose();
        return;
    }
    if (message["epoch"].toInt(-1) != epoch_) {
        return; // A late A result must not repaint B or a new A generation.
    }
    if (!message["ok"].toBool()) {
        failure();
        return;
    }
    busy_ = message["busy"].toBool();
    const auto value = message["value"].toObject();
    if (operation == "accounts") {
        fixtureWritable_ = (fixtureMode_ || managedProfile_) && value["fixture_writable"].toBool();
        ready_ = true;
        // The managed bridge has verified the copy and released its startup
        // writer before this reply. Resolve only the adjacent bundled worker.
        if (workspaceRegistry_ && fixtureWritable_ && !batchMode()) configureWorkspaceTranslation();
        setAccounts(value);
    } else if (!value.isEmpty()) {
        setProjects(value);
    }
    status_->setText(busy_ ? "Загрузка…" : (failed_ ? "Ошибка чтения" : "Готово"));
}

void Window::failure() {
    failed_ = true;
    registryOperation_.clear();
    fixtureWritable_ = false;
    pinPending_=false;
    if (sourceEditDone_) {
        auto done = std::move(sourceEditDone_);
        sourceEditDone_ = {};
        sourceEditRequest_ = {};
        done(false);
    }
    busy_ = false;
    poll_.stop();
    {
        const QSignalBlocker block(projects_->selectionModel());
        projectModel_->removeRows(0, projectModel_->rowCount());
    }
    accounts_->setEnabled(false);
    projects_->setEnabled(false);
    for (auto *filter : {active_, completed_, archive_}) {
        filter->setEnabled(false);
    }
    status_->setText("Не удалось загрузить данные");
    updateCounters();
}

void Window::choose() {
    if (failed_ || !ready_) {
        return;
    }
    ++epoch_;
    const auto rows = accounts_->selectionModel()->selectedRows(0);
    QJsonValue id;
    QString context = "Выберите аккаунт";
    if (!rows.isEmpty()) {
        const auto row = rows.front().row();
        const auto account = accountModel_->index(row, 0).data(Qt::UserRole).toLongLong();
        id = QJsonValue(account);
        context = account == 0 ? "⚠ Непривязанные старые проекты"
                              : "Проекты: " + accountModel_->index(row, 1).data().toString();
    }
    buttons_.value("claim_legacy_project_button")->setVisible(!id.isNull() && id.toInteger() == 0);
    context_->setText(context + (id.isNull() ? "" : " — загрузка…"));
    {
        const QSignalBlocker block(projects_->selectionModel());
        projectModel_->removeRows(0, projectModel_->rowCount());
    }
    busy_ = true;
    updateCounters();
    send({{"op", "choose"}, {"account", id}});
}

void Window::setFilters() {
    if (!ready_ || failed_) {
        return;
    }
    ++epoch_;
    projects_->setEnabled(false);
    updateRegistryActions();
    send({{"op", "filters"}, {"active", active_->isChecked()},
          {"completed", completed_->isChecked()}, {"archive", archive_->isChecked()}});
}

void Window::sortProjects(int column, Qt::SortOrder order) {
    if (!ready_ || failed_) return;
    ++epoch_;
    projects_->setEnabled(false);
    updateRegistryActions();
    send({{"op", "sort"}, {"column", column}, {"descending", order == Qt::DescendingOrder}});
}

void Window::projectMenu(const QPoint &point) {
    const auto index = projects_->indexAt(point);
    if (!index.isValid() || !projects_->isEnabled() || index.data(Qt::UserRole).toLongLong() <= 0) return;
    auto *menu = new QMenu(projects_);
    menu->setAttribute(Qt::WA_DeleteOnClose);
    auto *toggle = menu->addAction(index.data(Qt::UserRole + 2).toBool() ? "Открепить" : "Закрепить");
    const auto owners = accounts_->selectionModel()->selectedRows(0);
    toggle->setEnabled(fixtureWritable() && loaded() && owners.size() == 1);
    if (toggle->isEnabled()) {
        const auto account = owners.front().data(Qt::UserRole).toLongLong();
        const auto id = index.data(Qt::UserRole).toLongLong();
        const auto pinned = !index.data(Qt::UserRole + 2).toBool();
        const auto generation = epoch_;
        connect(toggle, &QAction::triggered, this, [this, account, id, pinned, generation] {
            pinProject(account, id, pinned, generation);
        });
    }
    menu->popup(projects_->viewport()->mapToGlobal(point));
}

void Window::pinProject(qint64 account, qint64 id, bool pinned, int generation) {
    if (!fixtureWritable() || !loaded() || generation != epoch_ || !projects_->isEnabled()) return;
    pinPending_=true;
    ++epoch_;
    busy_ = true;
    projects_->setEnabled(false);
    status_->setText("Сохранение…");
    send({{"op", "pin"}, {"account", QJsonValue(account)}, {"id", QJsonValue(id)}, {"pinned", pinned}});
}

void Window::selectIds() {
    QJsonArray ids;
    for (const auto &index : projects_->selectionModel()->selectedRows(0)) {
        ids.append(QJsonValue(index.data(Qt::UserRole).toLongLong()));
    }
    send({{"op", "select_ids"}, {"ids", ids}});
    updateCounters();
}

bool Window::saveSourceCopy(qint64 account,qint64 project,qint64 source,qint64 chapter,
                            const QString &revision,const QString &text,std::function<void(bool)> done) {
    return saveChapterEdit("source_edit",account,project,source,chapter,revision,text,std::move(done));
}
bool Window::saveTranslation(qint64 account,qint64 project,qint64 source,qint64 chapter,
                             const QString &revision,const QString &html,std::function<void(bool)> done) {
    return saveChapterEdit("translation_edit",account,project,source,chapter,revision,html,std::move(done));
}
bool Window::saveChapterEdit(const QString &operation,qint64 account,qint64 project,qint64 source,qint64 chapter,
                            const QString &revision,const QString &text,std::function<void(bool)> done) {
    if (source <= 0 || chapter <= 0 || revision.size() != 64 ||
        text.trimmed().isEmpty() || text.toUtf8().size() > 200000) return false;
    QJsonObject request{{"op",operation},{"account",QJsonValue(account)},{"id",QJsonValue(project)},
        {"source",QJsonValue(source)},{"chapter",QJsonValue(chapter)},{"revision",revision},{"text",text}};
    return submitFixtureWrite(request,std::move(done));
}

bool Window::saveProjectControl(QJsonObject request,std::function<void(bool)> done) {
    const auto op=request["op"].toString();
    if (op!="project_lifecycle" && op!="chapter_link" && op!="chapter_unlink" && op!="glossary_edit" && op!="file_import"
        && op!="source_monitor_flag" && op!="source_add" && op!="project_delete") return false;
    if ((op=="file_import" || op=="source_monitor_flag" || op=="source_add" || op=="project_delete") && !workspaceRegistry_) return false;
    return submitFixtureWrite(request,std::move(done));
}

bool Window::submitFixtureWrite(QJsonObject request,std::function<void(bool)> done) {
    const auto account=request["account"].toInteger(-1);
    if (!fixtureWritable() || !loaded() || !done ||
        backend_.state()!=QProcess::Running || account<0 || request["id"].toInteger()<=0) return false;
    const auto owners=accounts_->selectionModel()->selectedRows(0);
    if (owners.size()!=1 || owners.front().data(Qt::UserRole).toLongLong()!=account) return false;
    // The persistent bridge bounds the JSON line at 262144 bytes.
    if (QJsonDocument(request).toJson(QJsonDocument::Compact).size()>260000) return false;
    sourceEditRequest_ = request;
    sourceEditRequest_.remove("text");
    sourceEditRequest_.remove("changes");
    sourceEditDone_ = std::move(done);
    send(request);
    return true;
}


void Window::configureWorkspaceTranslation() {
    if (!workspaceRegistry_ || !managedProfile_ || !fixtureWritable_ || batchMode()) return;
#ifdef Q_OS_WIN
    const auto name=QStringLiteral("fuul_translate_batch.exe");
#else
    const auto name=QStringLiteral("fuul_translate_batch");
#endif
    const QDir application(QCoreApplication::applicationDirPath());
    const QFileInfo program(application.filePath(name));
    if (!program.isFile() || program.isSymLink() || program.canonicalFilePath().isEmpty()
        || program.canonicalPath()!=application.canonicalPath()) return;
    // Enabling the controls does not approve any external request. The
    // existing batch review and first-send handshake remain mandatory.
    configureBatch(program.canonicalFilePath(),true);
}

namespace {
QString taskScope(qint64 account,qint64 project) {
    return QString::number(account)+":"+QString::number(project);
}
}

TaskSnapshot Window::translationTask(qint64 account,qint64 project) const {
    const auto key=taskScope(account,project);
    const auto existing=translationTasks_.constFind(key);
    if (existing!=translationTasks_.constEnd()) return existing.value();
    auto retained=retainedTranslationTask(account,project);
    if (!retained.kind.isEmpty()) return retained;
    TaskSnapshot idle;
    idle.executor=batchMode() || !translator_.isEmpty()?
        "Gemini Translator: исполнитель настроен":"Gemini Translator: исполнитель не настроен в этом режиме";
    idle.status="Нет заданий в текущем сеансе";
    idle.network="Не проверялась · активных запросов нет";
    return idle;
}

TaskObserver Window::translationTaskObserver(qint64 account,qint64 project,qint64 source) {
    const QPointer<Window> self(this);
    return [self,account,project,source](const TaskSnapshot &value) {
        if (!self || account<0 || project<=0 || source<=0) return;
        auto snapshot=value;
        snapshot.source=source;
        const auto key=taskScope(account,project);
        if (!self->translationTasks_.contains(key) && self->translationTasks_.size()>=64)
            self->translationTasks_.erase(self->translationTasks_.begin());
        self->translationTasks_.insert(key,snapshot);
        for (auto *dialog:self->findChildren<QDialog*>("project_card",Qt::FindDirectChildrenOnly))
            if (auto *card=dynamic_cast<ProjectCard*>(dialog))
                card->presentTranslationTask(account,project,snapshot);
    };
}
