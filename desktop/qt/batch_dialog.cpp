#include "batch_dialog.h"
#include <QCloseEvent>
#include <QJsonDocument>
#include <QLabel>
#include <QProgressBar>
#include <QPushButton>
#include <QVBoxLayout>

BatchDialog::BatchDialog(const QString &program,const QStringList &arguments,const QJsonArray &chapters,
                         int workers,bool resume,QWidget *parent,const QJsonArray &waves,bool recovery,
                         const QJsonObject &repairApproval,int repairPrefix)
    : QDialog(parent),protocol_(chapters,workers,resume,waves,recovery,repairPrefix),
      repairApproval_(QJsonDocument(repairApproval).toJson(QJsonDocument::Compact)),
      live_(!waves.isEmpty()),recovery_(recovery),repair_(repairPrefix>=0) {
    setObjectName("translation_batch_job");
    setWindowTitle(repair_?"Выборочный доперевод Gemini":(recovery_?"Локальное восстановление Gemini — без запросов":
        (live_?"Очередь Gemini — реальный запрос, испытательный профиль":
        "Очередь перевода — записанные ответы")));
    setModal(true);
    setMinimumWidth(480);
    auto *layout=new QVBoxLayout(this);
    auto *summary=new QLabel(QString("Глав: %1 · Исполнителей: %2 · %3")
        .arg(protocol_.total()).arg(workers).arg(recovery_?"Локальный импорт":
            (resume?"Возобновление":"Новый пакет")));
    layout->addWidget(summary);
    status_=new QLabel("Проверка задания и сохранённых ревизий…");
    status_->setObjectName("batch_status");
    status_->setTextFormat(Qt::PlainText);
    status_->setWordWrap(true);
    layout->addWidget(status_);
    progress_=new QProgressBar;
    progress_->setObjectName("batch_progress");
    progress_->setRange(0,protocol_.total());
    progress_->setValue(protocol_.saved());
    layout->addWidget(progress_);
    stop_=new QPushButton("Стоп после текущей операции");
    stop_->setObjectName("batch_stop");
    close_=new QPushButton("Закрыть");
    close_->setObjectName("batch_close");
    close_->setEnabled(false);
    if (live_ || repair_) {
        begin_=new QPushButton(repair_?"Разрешить один запрос доперевода":"Разрешить первую отправку Gemini");
        begin_->setObjectName("batch_begin_send");
        begin_->setAutoDefault(false);
        begin_->setDefault(false);
        begin_->setEnabled(false);
        layout->addWidget(begin_);
        connect(begin_,&QPushButton::clicked,this,&BatchDialog::permitFirstSend);
    }
    layout->addWidget(stop_);
    layout->addWidget(close_);
    connect(stop_,&QPushButton::clicked,this,&BatchDialog::stop);
    connect(close_,&QPushButton::clicked,this,&QDialog::accept);
    process_.setProgram(program);
    process_.setArguments(arguments);
    if (repair_) {
        connect(&process_,&QProcess::started,this,[this]{
            const auto bytes=repairApproval_+'\n';
            if (process_.write(bytes)!=bytes.size()) fault();
        });
    }
    connect(&process_,&QProcess::readyReadStandardOutput,this,&BatchDialog::consume);
    connect(&process_,&QProcess::readyReadStandardError,this,[this]{process_.readAllStandardError();});
    connect(&process_,qOverload<int,QProcess::ExitStatus>(&QProcess::finished),this,&BatchDialog::complete);
    connect(&process_,&QProcess::errorOccurred,this,[this](QProcess::ProcessError error){
        fault();
        if (error==QProcess::FailedToStart) complete(-1,QProcess::CrashExit);
    });
}

BatchDialog::~BatchDialog() {
    disconnect(&process_,nullptr,this,nullptr);
    if (process_.state()!=QProcess::NotRunning) {
        process_.closeWriteChannel();
        process_.waitForFinished(60000);
    }
}

void BatchDialog::start() { process_.start(); }

void BatchDialog::stop() {
    if (finished_ || stopRequested_ || faulted_) return;
    stopRequested_=true;
    stop_->setEnabled(false);
    status_->setText("Остановка на ближайшей границе; ожидается подтверждение…");
    if (begin_) begin_->setEnabled(false);
    if (!pendingFirst_.isEmpty()) permitFirstSend();
}

void BatchDialog::reject() {
    if (finished_) QDialog::reject();
    else stop();
}

void BatchDialog::closeEvent(QCloseEvent *event) {
    if (!finished_) { stop(); event->ignore(); return; }
    QDialog::closeEvent(event);
}

void BatchDialog::fault() {
    if (faulted_) return;
    faulted_=true;
    if (begin_) begin_->setEnabled(false);
    stop_->setEnabled(false);
    status_->setText("HOLD: нарушение протокола; ожидается завершение процесса");
    process_.closeWriteChannel();
}

void BatchDialog::consume() {
    const auto bytes=process_.readAllStandardOutput();
    if (faulted_) return;
    buffer_+=bytes;
    if (buffer_.size()>128*1024) { fault(); return; }
    qsizetype end;
    while ((end=buffer_.indexOf('\n'))>=0 && !faulted_) {
        const auto line=buffer_.left(end);
        buffer_.remove(0,end+1);
        QJsonParseError error;
        const auto doc=QJsonDocument::fromJson(line,&error);
        if (error.error!=QJsonParseError::NoError || !doc.isObject()) { fault(); return; }
        event(doc.object());
    }
}

void BatchDialog::event(const QJsonObject &message) {
    if ((live_ || repair_) && !firstReviewed_) {
        const auto expected=repair_?QStringLiteral("repair"):QStringLiteral("translate");
        if (!pendingFirst_.isEmpty() || message["event"]!=expected
            || message["done"].toInteger(-1)!=(repair_?protocol_.saved():0)
            || message["total"].toInteger(-1)!=protocol_.total()) {
            fault(); return;
        }
        pendingFirst_=message;
        if (stopRequested_) { permitFirstSend(); return; }
        status_->setText("Задание проверено. Запросы ещё не отправлены. Разрешите отправку или остановите пакет.");
        begin_->setEnabled(true);
        return;
    }
    acceptEvent(message);
}

void BatchDialog::permitFirstSend() {
    if (pendingFirst_.isEmpty() || faulted_ || finished_) return;
    const auto message=pendingFirst_;
    pendingFirst_=QJsonObject{};
    firstReviewed_=true;
    begin_->setEnabled(false);
    acceptEvent(message);
}

void BatchDialog::acceptEvent(const QJsonObject &message) {
    const auto reply=protocol_.accept(message,stopRequested_);
    if (reply==BatchProtocol::Fault) { fault(); return; }
    progress_->setValue(protocol_.saved());
    if (!stopRequested_) status_->setText(QString("Сохранено по журналу: %1 из %2")
        .arg(protocol_.saved()).arg(protocol_.total()));
    if (reply==BatchProtocol::NoReply) return;
    const QByteArray bytes=reply==BatchProtocol::Cancel?"cancel\n":"continue\n";
    if (process_.write(bytes)!=bytes.size()) fault();
}

void BatchDialog::complete(int code,QProcess::ExitStatus exit) {
    if (finished_) return;
    consume();
    finished_=true;
    process_.readAllStandardError();
    confirmed_=exit==QProcess::NormalExit && code==0 && !faulted_ && buffer_.isEmpty()
        && pendingFirst_.isEmpty() && protocol_.confirmed();
    cancelled_=confirmed_ && protocol_.cancelled();
    if (confirmed_) {
        QString state=cancelled_?"Остановлено":"Готово";
        if (recovery_ && protocol_.terminalStatus()=="BATCH_HELD") state="HOLD: требуется проверка";
        if (recovery_ && protocol_.terminalStatus()=="BATCH_RECOVERY_PENDING") state="Остались неподтверждённые главы";
        QString summary=QString("%1: сохранено %2 из %3")
            .arg(state).arg(protocol_.saved()).arg(protocol_.total());
        if (repair_ && protocol_.terminalStatus()=="REPAIR_RECEIVED")
            summary="Ответ доперевода сохранён и проверен. Выполните локальный импорт через меню восстановления.";
        if ((live_ || repair_) && cancelled_) summary+=". Задание сохранено; автоматический повтор запрещён.";
        status_->setText(summary);
    }
    else status_->setText("HOLD: результат не подтверждён; повторный запуск заблокирован");
    if (begin_) begin_->setEnabled(false);
    stop_->setEnabled(false);
    close_->setEnabled(true);
}
