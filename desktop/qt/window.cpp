#include "window.h"
#include <QDate>
#include <QJsonDocument>
#include <QJsonArray>
#include <QSignalBlocker>
#include <QMenu>

Window::Window(const QString &backend, const QString &database) {
    build();
    connectView();
    connect(&backend_, &QProcess::started, this, [this] { send({{"op", "accounts"}}); });
    connect(&backend_, &QProcess::readyReadStandardOutput, this, &Window::receive);
    connect(&backend_, &QProcess::readyReadStandardError, this, [this] {
        backend_.readAllStandardError(); // Do not display or persist untrusted errors.
    });
    connect(&backend_, &QProcess::errorOccurred, this, [this](QProcess::ProcessError) { failure(); });
    connect(&backend_, qOverload<int, QProcess::ExitStatus>(&QProcess::finished),
            this, [this](int, QProcess::ExitStatus) { failure(); });
    connect(&poll_, &QTimer::timeout, this, [this] {
        if (busy_ && !pollPending_ && !failed_) {
            pollPending_ = true;
            send({{"op", "poll"}});
        }
    });
    poll_.start(80);
    backend_.setProgram(backend);
    backend_.setArguments({database});
    backend_.start();
}

Window::~Window() {
    poll_.stop();
    disconnect(&backend_, nullptr, this, nullptr);
    backend_.closeWriteChannel();
    // Read-only child: normal EOF joins the reader. A hung child can be killed
    // without an in-flight write or claim. Never use this for publication workers.
    if (!backend_.waitForFinished(3000)) {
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
}

void Window::send(QJsonObject message) {
    if (failed_ || backend_.state() != QProcess::Running) {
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
    if (operation == "poll") {
        pollPending_ = false;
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
        ready_ = true;
        setAccounts(value);
    } else if (!value.isEmpty()) {
        setProjects(value);
    }
    status_->setText(busy_ ? "Загрузка…" : (failed_ ? "Ошибка чтения" : "Готово"));
}

void Window::failure() {
    failed_ = true;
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
    updateCounters();
    busy_ = true;
    send({{"op", "choose"}, {"account", id}});
}

void Window::setFilters() {
    if (!ready_ || failed_) {
        return;
    }
    ++epoch_;
    projects_->setEnabled(false);
    send({{"op", "filters"}, {"active", active_->isChecked()},
          {"completed", completed_->isChecked()}, {"archive", archive_->isChecked()}});
}

void Window::sortProjects(int column, Qt::SortOrder order) {
    if (!ready_ || failed_) return;
    ++epoch_;
    projects_->setEnabled(false);
    send({{"op", "sort"}, {"column", column}, {"descending", order == Qt::DescendingOrder}});
}

void Window::projectMenu(const QPoint &point) {
    const auto index = projects_->indexAt(point);
    if (!index.isValid() || !projects_->isEnabled() || index.data(Qt::UserRole).toLongLong() <= 0) return;
    auto *menu = new QMenu(projects_);
    menu->setAttribute(Qt::WA_DeleteOnClose);
    auto *toggle = menu->addAction(index.data(Qt::UserRole + 2).toBool() ? "Открепить" : "Закрепить");
    toggle->setEnabled(false); // The write gate is not integrated yet.
    menu->popup(projects_->viewport()->mapToGlobal(point));
}

void Window::selectIds() {
    QJsonArray ids;
    for (const auto &index : projects_->selectionModel()->selectedRows(0)) {
        ids.append(QJsonValue(index.data(Qt::UserRole).toLongLong()));
    }
    send({{"op", "select_ids"}, {"ids", ids}});
    updateCounters();
}
