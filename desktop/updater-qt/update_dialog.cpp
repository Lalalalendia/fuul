#include "update_dialog.h"
#include <QCloseEvent>
#include <QJsonDocument>
#include <QJsonParseError>
#include <limits>

namespace {
constexpr int frameLimit = 4096;
constexpr qint64 maxArchive = 512LL * 1024 * 1024;
bool stringOrNull(const QJsonValue &value) {
    return value.isString() || value.isNull();
}
}

UpdateDialog::UpdateDialog(const QString &backend, QWidget *parent, bool automatic)
    : QDialog(parent), automatic_(automatic) {
    buildView();
    process_.setProcessChannelMode(QProcess::SeparateChannels);
    connect(&process_, &QProcess::started, this, [this] {
        send(closing_ ? QStringLiteral("close") : QStringLiteral("status"));
    });
    connect(&process_, &QProcess::readyReadStandardOutput, this, &UpdateDialog::receive);
    connect(&process_, &QProcess::readyReadStandardError, this, [this] {
        // Child diagnostics are not trusted as UI status or command replies.
        process_.readAllStandardError();
    });
    connect(&process_, &QProcess::finished, this, &UpdateDialog::finished);
    connect(&process_, &QProcess::errorOccurred, this, [this](QProcess::ProcessError) {
        if (!failed_ && !closeAcknowledged_) fail(tr("Не удалось запустить или связаться с модулем обновления."));
    });
    connect(&poll_, &QTimer::timeout, this, &UpdateDialog::tick);
    poll_.start(200);
    deadline_.start();
    process_.start(backend, {QStringLiteral("--stdio")});
}

UpdateDialog::~UpdateDialog() {
    poll_.stop();
    process_.disconnect(this);
    if (process_.state() != QProcess::NotRunning) {
        process_.kill(); // Only this owned presentation-side helper.
        process_.waitForFinished(2000);
    }
}

void UpdateDialog::send(const QString &operation) {
    if (failed_ || waitingId_ || process_.state() != QProcess::Running) return;
    if (nextId_ == std::numeric_limits<int>::max()) {
        fail(tr("Исчерпан диапазон идентификаторов запросов."));
        return;
    }
    waitingId_ = nextId_++;
    waitingOp_ = operation;
    const QJsonObject request{{"protocol", 1}, {"id", waitingId_}, {"op", operation}};
    auto bytes = QJsonDocument(request).toJson(QJsonDocument::Compact) + '\n';
    deadline_.restart();
    if (process_.write(bytes) != bytes.size()) {
        fail(tr("Не удалось отправить запрос модулю обновления."));
    }
    render();
}

bool UpdateDialog::applyStatus(const QJsonObject &reply) {
    const auto statusValue = reply.value("status");
    if (!statusValue.isObject() || !reply.value("current_version").isString()
        || !reply.value("channel_ready").isBool()
        || !reply.value("install_supported").isBool()
        || !stringOrNull(reply.value("error"))) return false;
    const auto status = statusValue.toObject();
    const auto state = status.value("state").toString();
    const QStringList allowed{"idle", "checking", "latest", "available", "downloading",
                              "cancelling", "cancelled", "ready", "package_claimed", "failed"};
    if (!allowed.contains(state)) return false;
    const bool versioned = state == "available" || state == "downloading" || state == "ready"
        || state == "package_claimed";
    if (versioned && (!status.value("version").isString() || status.value("version").toString().isEmpty()))
        return false;
    const qint64 total = state == "available" ? status.value("bytes").toInteger(-1)
        : state == "downloading" ? status.value("total").toInteger(-1) : 0;
    const qint64 done = state == "downloading" ? status.value("done").toInteger(-1) : 0;
    if ((state == "available" || state == "downloading") && (total <= 0 || total > maxArchive || done < 0 || done > total))
        return false;
    if (state == "failed" && !status.value("error").isString()) return false;
    current_ = reply.value("current_version").toString();
    if (current_.isEmpty()) return false;
    state_ = state;
    offered_ = status.value("version").toString();
    channelReady_ = reply.value("channel_ready").toBool();
    installSupported_ = reply.value("install_supported").toBool();
    total_ = total;
    done_ = done;
    error_ = state == "failed" ? status.value("error").toString() : reply.value("error").toString();
    ready_ = true;
    return true;
}

void UpdateDialog::receive() {
    const auto bytes = process_.readAllStandardOutput();
    if (failed_) return;
    incoming_ += bytes;
    const auto end = incoming_.indexOf('\n');
    if (incoming_.size() > frameLimit || (end >= 0 && end + 1 != incoming_.size())) {
        fail(tr("Некорректный ответ модуля обновления."));
        return;
    }
    if (end < 0) return;
    QJsonParseError parseError{};
    const auto doc = QJsonDocument::fromJson(incoming_.left(end), &parseError);
    incoming_.clear();
    const auto reply = doc.object();
    const bool expectedClose = waitingOp_ == "close";
    const bool preparing = waitingOp_ == "prepare_restart";
    if (!waitingId_ || parseError.error != QJsonParseError::NoError || !doc.isObject()
        || reply.value("protocol").toInteger(-1) != 1
        || reply.value("id").toInteger(-1) != waitingId_
        || !reply.value("ok").isBool() || !reply.value("closed").isBool()
        || reply.value("closed").toBool() != expectedClose || !applyStatus(reply)) {
        fail(tr("Получен неподтверждённый ответ модуля обновления."));
        return;
    }
    waitingId_ = 0;
    waitingOp_.clear();
    if (expectedClose) {
        if (!reply.value("ok").toBool()) {
            fail(tr("Не подтверждено завершение модуля обновления."));
            return;
        }
        closeAcknowledged_ = true;
        process_.closeWriteChannel();
        deadline_.restart();
    } else if (closing_) {
        send("close");
    }
    render();
    if (!expectedClose && preparing && !reply.value("ok").toBool() && automatic_)
        openManually();
    if (!expectedClose) advanceAutomatic();
}

void UpdateDialog::openManually() {
    automatic_ = false;
    if (closing_) return;
    open();
    raise();
    activateWindow();
}

void UpdateDialog::advanceAutomatic() {
    if (!automatic_ || closing_ || failed_) return;
    // The Rust controller is the sole source of channel readiness. Do not
    // show a nag or send a network request on an unprovisioned build.
    if (!channelReady_) {
        automatic_ = false;
        close();
    } else if (state_ == "idle" && !automaticStarted_) {
        automaticStarted_ = true;
        send("check");
    } else if (state_ == "available") {
        if (installSupported_) send("download");
        else openManually();
    } else if (state_ == "ready") {
        if (installSupported_) send("prepare_restart");
        else openManually();
    } else if (state_ == "package_claimed") {
        openManually();
    } else if (state_ == "latest" || state_ == "failed" || state_ == "cancelled") {
        automatic_ = false;
        close();
    }
}

void UpdateDialog::tick() {
    if (failed_) return;
    const qint64 budget=waitingOp_=="prepare_restart" ? 180000 : 10000;
    if ((!ready_ || waitingId_ || closeAcknowledged_) && deadline_.isValid() && deadline_.elapsed() > budget) {
        fail(tr("Модуль обновления не ответил вовремя."));
        return;
    }
    if (closing_ || waitingId_ || !ready_) return;
    if (state_ == "checking" || state_ == "downloading" || state_ == "cancelling")
        send("status");
}

void UpdateDialog::fail(const QString &message) {
    if (automatic_) {
        automatic_ = false;
        closing_ = true;
    }
    failed_ = true;
    ready_ = false;
    waitingId_ = 0;
    state_ = "disconnected";
    error_ = message;
    if (process_.state() != QProcess::NotRunning) process_.kill();
    render();
    if (closing_) QTimer::singleShot(0, this, [this] { close(); });
}

void UpdateDialog::finished(int exitCode, QProcess::ExitStatus exitStatus) {
    if (!failed_ && process_.bytesAvailable() > 0) receive();
    cleanClose_ = closeAcknowledged_ && !failed_ && incoming_.isEmpty()
        && exitStatus == QProcess::NormalExit && exitCode == 0;
    if (!cleanClose_ && !failed_) fail(tr("Модуль обновления завершился без подтверждения."));
    if (closing_) QTimer::singleShot(0, this, [this] { close(); });
}

void UpdateDialog::closeEvent(QCloseEvent *event) {
    if (process_.state() == QProcess::NotRunning) {
        event->accept();
        return;
    }
    event->ignore();
    closing_ = true;
    if (!waitingId_ && !closeAcknowledged_ && !failed_) send("close");
    render();
}
