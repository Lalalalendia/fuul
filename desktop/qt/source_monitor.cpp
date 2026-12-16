//! Background monitor: explicit per-preview-workspace opt-in, one TOC per tick.
#include "window.h"
#include <QApplication>
#include <QComboBox>
#include <QDateTime>
#include <QDialogButtonBox>
#include <QDir>
#include <QFile>
#include <QFileInfo>
#include <QFormLayout>
#include <QJsonDocument>
#include <QMessageBox>
#include <QSaveFile>

namespace {
bool allowedHours(int n) { return n==1 || n==3 || n==6 || n==12 || n==24; }

QJsonObject loadMonitorSettings(const QString &path) {
    const QFileInfo info(path);
    QFile file(path);
    if (!info.isFile() || info.isSymLink() || info.size()>4096 || !file.open(QIODevice::ReadOnly)) return {};
    return QJsonDocument::fromJson(file.read(4097)).object();
}
}

QString Window::sourceMonitorSettingsPath() const {
    return QFileInfo(backend_.arguments().front()).dir().filePath(".fuul-source-monitor-ui.json");
}

void Window::configureSourceMonitor() {
    const auto settings=loadMonitorSettings(sourceMonitorSettingsPath());
    const int hours=settings["hours"].toInt(-1);
    if (settings["version"]==1 && settings["enabled"].isBool() && allowedHours(hours)) {
        monitorHours_=hours;
        monitorEnabled_=settings["enabled"].toBool();
    }
    auto *button=buttons_.value("source_monitor_button");
    button->show();
    connect(button,&QPushButton::clicked,this,&Window::openSourceMonitorSettings);
    monitorTimer_.setObjectName("source_monitor_timer");
    monitorTimer_.setInterval(120000);
    connect(&monitorTimer_,&QTimer::timeout,this,&Window::startSourceMonitorTick);
    connect(&monitorWorker_,&QProcess::readyReadStandardOutput,this,&Window::receiveSourceMonitor);
    connect(&monitorWorker_,&QProcess::started,this,[this]{
        if (draining_ || monitorPaused_) { monitorWorker_.closeWriteChannel(); return; }
        const auto request=QJsonDocument(QJsonObject{
            {"consent","RUN_ENABLED_SOURCE_MONITOR_TICK"},
            {"now",QDateTime::currentSecsSinceEpoch()},{"interval_hours",monitorHours_},
            {"after",monitorCursor_}
        }).toJson(QJsonDocument::Compact)+'\n';
        if (monitorWorker_.write(request)!=request.size()) {
            monitorFault_=true;
            monitorWorker_.closeWriteChannel();
        }
    });
    connect(&monitorWorker_,&QProcess::errorOccurred,this,[this](QProcess::ProcessError error){
        if (error==QProcess::FailedToStart) finishSourceMonitor(false);
    });
    connect(&monitorWorker_,qOverload<int,QProcess::ExitStatus>(&QProcess::finished),
            this,[this](int code,QProcess::ExitStatus status){
        receiveSourceMonitor();
        finishSourceMonitor(code==0 && status==QProcess::NormalExit);
    });
    monitorTimer_.start();
}

void Window::updateSourceMonitorAction() {
    auto *button=buttons_.value("source_monitor_button");
    const bool running=monitorWorker_.state()!=QProcess::NotRunning;
    button->setEnabled(!draining_ && (running || (loaded() && fixtureWritable())));
    button->setText(running?"Остановить мониторинг":
                    monitorPaused_?"Мониторинг: пауза":monitorEnabled_?"Мониторинг: вкл.":"Мониторинг: выкл.");
    button->setToolTip("Обновление открытых оглавлений без сбора текста, перевода и публикации");
}

void Window::openSourceMonitorSettings() {
    if (monitorWorker_.state()!=QProcess::NotRunning) {
        monitorPaused_=true;
        monitorWorker_.closeWriteChannel();
        status_->setText("Мониторинг: остановка после текущего запроса или записи");
        return;
    }
    if (!workspaceRegistry_ || !loaded() || !fixtureWritable()) return;
    QDialog dialog(this);
    dialog.setObjectName("source_monitor_settings");
    dialog.setWindowTitle("Обновление источников");
    QFormLayout form(&dialog);
    auto *enabled=new QCheckBox("Проверять оглавления в фоне");
    enabled->setObjectName("source_monitor_enabled");
    enabled->setChecked(monitorEnabled_ && !monitorPaused_);
    auto *hours=new QComboBox;
    hours->setObjectName("source_monitor_hours");
    for (int n:{1,3,6,12,24}) hours->addItem(QString("%1 ч").arg(n),n);
    hours->setCurrentIndex(hours->findData(monitorHours_));
    auto *hint=new QLabel("Действует для всех аккаунтов этой локальной копии и только для источников с флагом «Авто». "
        "Поддерживаются 69shuba, 101kanshu и 101kks. До одного открытого HTTPS-оглавления за проход, "
        "без входа и обхода ограничений. Отключите мониторинг, если использование сайта не разрешено.");
    hint->setWordWrap(true);
    form.addRow(enabled);
    form.addRow("Интервал успешной проверки:",hours);
    form.addRow(hint);
    auto *actions=new QDialogButtonBox(QDialogButtonBox::Save|QDialogButtonBox::Cancel);
    form.addRow(actions);
    connect(actions,&QDialogButtonBox::accepted,&dialog,&QDialog::accept);
    connect(actions,&QDialogButtonBox::rejected,&dialog,&QDialog::reject);
    if (dialog.exec()!=QDialog::Accepted || !fixtureWritable()) return;
    const auto path=sourceMonitorSettingsPath();
    if (QFileInfo(path).isSymLink()) {
        QMessageBox::warning(this,"Мониторинг","Недопустимый путь настроек.");
        return;
    }
    const auto bytes=QJsonDocument(QJsonObject{{"version",1},{"enabled",enabled->isChecked()},
        {"hours",hours->currentData().toInt()}}).toJson(QJsonDocument::Compact);
    QSaveFile file(path);
    if (!file.open(QIODevice::WriteOnly) || file.write(bytes)!=bytes.size() || !file.commit()) {
        QMessageBox::warning(this,"Мониторинг","Настройки не сохранены.");
        return;
    }
    monitorEnabled_=enabled->isChecked();
    monitorHours_=hours->currentData().toInt();
    monitorPaused_=false;
    updateSourceMonitorAction();
}

void Window::startSourceMonitorTick() {
    if (!monitorEnabled_ || monitorPaused_ || !workspaceRegistry_ || !managedProfile_
        || fixtureMode_ || !loaded() || !fixtureWritable() || !isVisible()
        || monitorWorker_.state()!=QProcess::NotRunning || QApplication::activeModalWidget()
        || QApplication::activePopupWidget()) return;
    for (auto *dialog:findChildren<QDialog*>()) if (dialog->isVisible()) return;
    const QDir root=QFileInfo(backend_.arguments().front()).dir();
    const QFileInfo retained(root.filePath(".fuul-translation-live-batch.json"));
    if (retained.exists() || retained.isSymLink()) return;
    monitorBuffer_.clear();
    monitorTerminal_=QJsonObject{};
    monitorFault_=false;
    monitorPhase_=0;
    collectionActive_=true;
    monitorWorker_.start(backend_.program(),{"--workspace-source-monitor-tick",root.absolutePath()});
    updateRegistryActions();
}

void Window::receiveSourceMonitor() {
    monitorBuffer_+=monitorWorker_.readAllStandardOutput();
    if (monitorBuffer_.size()>128*1024) monitorFault_=true;
    while (!monitorFault_ && monitorBuffer_.contains('\n')) {
        const auto end=monitorBuffer_.indexOf('\n');
        const auto value=QJsonDocument::fromJson(monitorBuffer_.left(end)).object();
        monitorBuffer_.remove(0,end+1);
        const auto event=value["event"].toString();
        const auto status=value["status"].toString();
        if (!monitorTerminal_.isEmpty()) monitorFault_=true;
        else if (event=="source_monitor_selected" && monitorPhase_==0 && value["cursor"].toInteger()>0) {
            monitorCursor_=value["cursor"].toInteger();
            monitorPhase_=1;
        } else if ((event=="source_monitor_probe" && monitorPhase_==1 && value["done"]==0 && value["total"]==1)
                   || (event=="source_monitor_commit" && monitorPhase_==2 && value["done"]==1 && value["total"]==1)) {
            ++monitorPhase_;
            bool proceed=!draining_ && !monitorPaused_ && monitorEnabled_ && !failed_
                && !QApplication::activeModalWidget() && !QApplication::activePopupWidget();
            for (auto *dialog:findChildren<QDialog*>()) if (dialog->isVisible()) proceed=false;
            if (!draining_ && !monitorPaused_) {
                const QByteArray ack=proceed?"continue\n":"cancel\n";
                if (monitorWorker_.write(ack)!=ack.size()) monitorFault_=true;
            }
        } else if (status=="IDLE" && monitorPhase_==0 && value["persisted"]==false && value["remote_requests"]==0
                   && value["cursor"].toInteger(-1)>=0) {
            monitorCursor_=value["cursor"].toInteger();
            monitorTerminal_=value;
        } else if (status=="CANCELLED" && monitorPhase_>=1 && value["persisted"]==false) {
            monitorTerminal_=value;
        } else if ((status=="SAVED" || status=="RETRY_SCHEDULED") && monitorPhase_==3
                   && value["persisted"]==true && value["source"].toObject()["id"].toInteger()==monitorCursor_) {
            monitorTerminal_=value;
        } else monitorFault_=true;
    }
    if (monitorFault_) {
        monitorBuffer_.clear();
        monitorWorker_.closeWriteChannel();
    }
}

void Window::finishSourceMonitor(bool clean) {
    const bool confirmed=clean && !monitorFault_ && monitorBuffer_.isEmpty() && !monitorTerminal_.isEmpty();
    const auto result=monitorTerminal_["status"].toString();
    monitorWorker_.readAllStandardError();
    collectionActive_=false;
    if (!confirmed) monitorPaused_=true;
    if (!draining_) {
        updateRegistryActions();
        if (!confirmed) status_->setText("Мониторинг приостановлен: нужна проверка локального состояния");
        else if (result=="SAVED") {
            choose();
            status_->setText("Мониторинг: оглавление проверено");
        } else if (result=="RETRY_SCHEDULED") status_->setText("Мониторинг: ошибка, повтор по сохранённому расписанию");
        else if (result=="CANCELLED") status_->setText("Мониторинг: остановлен");
    }
}
