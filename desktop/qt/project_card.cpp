#include "project_card.h"
#include "owned_read_process.h"
#include "card_quality.h"
#include "card_log.h"
#include "card_glossary.h"
#include <QJsonDocument>
#include <QScreen>
#include <QShowEvent>

ProjectCard::ProjectCard(const QString &backend, const QString &database, qint64 account,
                         qint64 project, QWidget *parent)
    : QDialog(parent), backend_(backend), database_(database), account_(account), project_(project) {
    setObjectName("project_card");
    setModal(true);
    setWindowTitle(QString("Проект #%1 — загрузка…").arg(project_));
    resize(1220, 820);
    build();
    timeout_.setSingleShot(true);
    connect(&timeout_, &QTimer::timeout, this, &ProjectCard::fail);
    request();
}

ProjectCard::~ProjectCard() {
    timeout_.stop();
    // Only query-only children exist here. No write transaction or live worker.
    for (auto *process : findChildren<QProcess*>()) {
        disconnect(process, nullptr, this, nullptr);
        if (process->state() != QProcess::NotRunning) {
            process->kill();
            process->waitForFinished(2000);
        }
    }
}

void ProjectCard::showEvent(QShowEvent *event) {
    QDialog::showEvent(event);
    QTimer::singleShot(0, this, [this] { fitScreen(); });
}

void ProjectCard::fitScreen() {
    auto *display = parentWidget() ? parentWidget()->screen() : screen();
    if (!display) return;
    const auto area = display->availableGeometry().adjusted(24, 24, -24, -24);
    const auto extra = frameGeometry().size() - size();
    resize(qMin(width(), qMax(1, area.width() - extra.width())),
           qMin(height(), qMax(1, area.height() - extra.height())));
    auto frame = frameGeometry();
    frame.moveCenter(area.center());
    move(qMax(area.left(), frame.left()), qMax(area.top(), frame.top()));
}

void ProjectCard::request(qint64 source) {
    const auto generation = ++generation_;
    timeout_.stop();
    if (reader_) {
        disconnect(reader_, nullptr, this, nullptr);
        connect(reader_, qOverload<int, QProcess::ExitStatus>(&QProcess::finished),
                reader_, &QObject::deleteLater);
        if (reader_->state() == QProcess::NotRunning) reader_->deleteLater();
        else reader_->kill();
        reader_.clear();
    }
    auto *proc = new OwnedReadProcess(this);
    reader_ = proc;
    proc->setProgram(backend_);
    QStringList args{"--card-read", database_, QString::number(account_), QString::number(project_)};
    if (source > 0) args << QString::number(source);
    proc->setArguments(args);
    connect(proc, qOverload<int, QProcess::ExitStatus>(&QProcess::finished),
            this, [this, proc, generation, source](int, QProcess::ExitStatus) {
        receive(proc, generation, source);
    });
    connect(proc, &QProcess::errorOccurred, this, [this, generation](QProcess::ProcessError) {
        if (generation == generation_) fail();
    });
    connect(proc, &QProcess::readyReadStandardError, this, [proc] { proc->readAllStandardError(); });
    connect(proc, &QProcess::readyReadStandardOutput, this, [this, proc, generation] {
        if (generation == generation_ && proc->bytesAvailable() > 64 * 1024 * 1024)
            fail();
    });
    timeout_.start(12000);
    proc->start();
}

void ProjectCard::receive(QProcess *proc, quint64 generation, qint64 source) {
    if (generation != generation_ || failed_) { proc->deleteLater(); return; }
    timeout_.stop();
    reader_.clear();
    const auto bytes = proc->readAllStandardOutput();
    const bool success = proc->exitStatus() == QProcess::NormalExit && proc->exitCode() == 0;
    proc->deleteLater();
    QJsonParseError error;
    const auto doc = QJsonDocument::fromJson(bytes, &error);
    if (!success || bytes.size() > 64 * 1024 * 1024 ||
        error.error != QJsonParseError::NoError || !doc.isObject()) { fail(); return; }
    if (source == 0) loadProject(doc.object());
    else loadSource(doc.object());
}

void ProjectCard::fail() {
    qualityOpenSource_=qualityOpenChapter_=0;
    glossary_->unavailable();
    failed_ = true;
    qualityPages_->invalidate();
    cardLog_->record("error","Источник","Ошибка чтения карточки","Данные не удалось загрузить");
    loaded_ = false;
    sourceLoaded_ = false;
    timeout_.stop();
    ++generation_;
    if (reader_ && reader_->state() != QProcess::NotRunning) reader_->kill();
    sources_->setEnabled(false);
    rulate_->setRowCount(0);
    toc_->setRowCount(0);
    status_->setText("Не удалось прочитать данные карточки");
    updateControls();
}

void ProjectCard::reject() {
    if (!controlPending_ && glossary_->canClose()) QDialog::reject();
}
void ProjectCard::accept() {
    if (!controlPending_ && glossary_->canClose()) QDialog::accept();
}
