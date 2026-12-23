#include "collection_dialog.h"
#include <QCloseEvent>
#include <QJsonArray>
#include <QJsonDocument>
#include <QLabel>
#include <QProgressBar>
#include <QPushButton>
#include <QRegularExpression>
#include <QVBoxLayout>
#include <algorithm>

CollectionDialog::CollectionDialog(const QString &program,const QStringList &arguments,
                                   int total,QWidget *parent,qint64 translationChapter,
                                   const QByteArray &initialInput)
    : QDialog(parent),total_(total),translationChapter_(translationChapter),
      liveTranslation_(arguments.value(0)=="--disposable-live-reviewed-translation-events" ||
                       arguments.value(0)=="--disposable-live-draft-translation-events"),
      publicSource_(arguments.value(0)=="--workspace-source-collect" ||
                    arguments.value(0)=="--workspace-auto-source-collect"),
      sourceId_(publicSource_?arguments.value(4).toLongLong():0) {
    if (publicSource_) {
        const auto request=QJsonDocument::fromJson(initialInput).object();
        for (const auto &index:request["indexes"].toArray()) sourceIndexes_.append(index.toInteger());
        std::sort(sourceIndexes_.begin(),sourceIndexes_.end());
    }
    setObjectName(translationChapter_?"translation_job":"collection_job");
    setWindowTitle(translationChapter_?(liveTranslation_?"Перевод главы — Gemini, испытание":
        "Перевод главы — записанный ответ"):(publicSource_?"Сбор оригиналов":"Сбор глав — испытательный профиль"));
    setModal(true);
    setMinimumWidth(440);
    auto *layout=new QVBoxLayout(this);
    status_=new QLabel(translationChapter_?"Резервирование и подготовка EPUB…":publicSource_?"Резервирование и проверка оглавления…":"Резервирование и запуск браузера…");
    status_->setObjectName("collection_status");
    status_->setWordWrap(true);
    status_->setTextFormat(Qt::PlainText);
    layout->addWidget(status_);
    progress_=new QProgressBar;
    progress_->setObjectName("collection_progress");
    progress_->setRange(0,total_);
    progress_->setValue(0);
    layout->addWidget(progress_);
    stop_=new QPushButton("Стоп");
    stop_->setObjectName("collection_stop");
    close_=new QPushButton("Закрыть");
    close_->setObjectName("collection_close");
    close_->setEnabled(false);
    layout->addWidget(stop_);
    layout->addWidget(close_);
    connect(stop_,&QPushButton::clicked,this,&CollectionDialog::requestStop);
    connect(close_,&QPushButton::clicked,this,&QDialog::accept);
    process_.setProgram(program);
    process_.setArguments(arguments);
    if (!initialInput.isEmpty()) {
        connect(&process_,&QProcess::started,this,[this,initialInput]{
            const auto payload=initialInput+'\n';
            if (process_.write(payload)!=payload.size()) fault();
        });
    }
    connect(&process_,&QProcess::readyReadStandardOutput,this,&CollectionDialog::consume);
    connect(&process_,&QProcess::readyReadStandardError,this,[this]{
        // This dialog only admits disposable, local fixture executors.
        // Keep bounded diagnostics in memory, never display their raw text.
        const auto bytes=process_.readAllStandardError();
        if (!liveTranslation_) errors_=(errors_+bytes).right(8192);
    });
    connect(&process_,qOverload<int,QProcess::ExitStatus>(&QProcess::finished),
            this,&CollectionDialog::complete);
    connect(&process_,&QProcess::errorOccurred,this,[this](QProcess::ProcessError error){
        fault();
        if (error==QProcess::FailedToStart) complete(-1,QProcess::CrashExit);
    });
}

CollectionDialog::~CollectionDialog() {
    // Normal window/card close is blocked until a terminal process receipt.
    // On unexpected application teardown EOF requests cooperative cancellation.
    disconnect(&process_,nullptr,this,nullptr);
    if (process_.state()!=QProcess::NotRunning) {
        process_.closeWriteChannel();
        process_.waitForFinished(60000);
    }
}

void CollectionDialog::start() {
    reportTranslationTask(TaskState::Waiting,"Запрос ещё не начат");
    process_.start();
}

void CollectionDialog::reportTranslationTask(TaskState state,const QString &network,int saved) {
    if (!translationChapter_ || !taskObserver_) return;
    TaskSnapshot snapshot;
    snapshot.kind="Перевод";
    snapshot.executor=liveTranslation_?"Gemini Translator · одна глава":"Gemini Translator · записанный ответ";
    snapshot.status=status_->text();
    snapshot.network=liveTranslation_?network:QString("Локальный режим · сеть не используется");
    snapshot.state=state;
    snapshot.done=saved;
    snapshot.total=1;
    snapshot.rows.append(TaskRow{QString("Глава #%1").arg(translationChapter_),state});
    taskObserver_(snapshot);
}

void CollectionDialog::requestStop() {
    if (finished_ || commitAdmitted_ || stopRequested_) return;
    stopRequested_=true;
    stop_->setEnabled(false);
    status_->setText(translationChapter_?"Остановка на границе перевода; сохранение очереди…":
                     "Остановка после текущего запроса; ожидается закрытие браузера…");
    reportTranslationTask(TaskState::Running,"Ожидается подтверждение остановки");
}

void CollectionDialog::reject() {
    if (finished_) QDialog::reject();
    else requestStop();
}

void CollectionDialog::closeEvent(QCloseEvent *event) {
    if (!finished_) { requestStop(); event->ignore(); return; }
    QDialog::closeEvent(event);
}

void CollectionDialog::fault() {
    if (faulted_) return;
    faulted_=true;
    stop_->setEnabled(false);
    status_->setText("HOLD: протокол задания нарушен; ожидается выход процесса");
    reportTranslationTask(TaskState::Held,"Состояние связи не подтверждено",-1);
    process_.closeWriteChannel();
}

void CollectionDialog::consume() {
    const auto bytes=process_.readAllStandardOutput();
    if (faulted_) return;
    buffer_+=bytes;
    if (buffer_.size()>16384) { fault(); return; }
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

void CollectionDialog::event(const QJsonObject &message) {
    if (!terminal_.isEmpty()) { fault(); return; }
    if (publicSource_) { publicEvent(message); return; }
    const auto stage=message["event"].toString();
    if (stage=="finished") { terminal_=message; return; }
    const auto done=message["done"].toInteger(-1);
    if (stopSent_ || commitAdmitted_ || message["total"].toInteger(-1)!=total_) { fault(); return; }
    if (stage==(translationChapter_?"translate":"capture") && done==last_+1 && done<=total_) {
        last_=static_cast<int>(done);
        progress_->setValue(last_);
        if (!stopRequested_) status_->setText(QString("Обработано %1 из %2 глав").arg(last_).arg(total_));
    } else if (stage=="commit" && done==total_ && last_==total_) {
        if (!stopRequested_) {
            commitAdmitted_=true;
            stop_->setEnabled(false);
            status_->setText(translationChapter_?"Результат проверен; сохранение главы SQLite…":
                             "Браузер закрыт; сохранение пакета SQLite…");
        }
    } else { fault(); return; }
    const QByteArray reply=stopRequested_?"cancel\n":"continue\n";
    if (stopRequested_) stopSent_=true;
    if (process_.write(reply)!=reply.size()) { fault(); return; }
    reportTranslationTask(TaskState::Running,commitAdmitted_?"Результат получен; ожидается сохранение":
        stopRequested_?"Ожидается остановка":"Отправка разрешена; результат ещё не подтверждён");
}

void CollectionDialog::complete(int code,QProcess::ExitStatus exit) {
    if (finished_) return;
    consume();
    finished_=true;
    exitCode_=code;
    exitStatus_=exit;
    const auto remainingErrors=process_.readAllStandardError();
    if (!liveTranslation_) errors_=(errors_+remainingErrors).right(8192);
    const auto inserted=terminal_["inserted"];
    const auto preserved=terminal_["preserved"];
    const auto unavailable=terminal_["unavailable"];
    const bool receipt=exit==QProcess::NormalExit && code==0 && !faulted_ && buffer_.isEmpty()
        && terminal_["worker_closed"]==QJsonValue(true) && terminal_["production_authority"]==QJsonValue(false);
    cancelled_=receipt && !translationChapter_ && stopSent_ && !commitAdmitted_
        && terminal_["cancelled"]==QJsonValue(true) && inserted.isArray() && inserted.toArray().isEmpty();
    const bool saved=receipt && commitAdmitted_ && !stopSent_ && terminal_.value("cancelled").isUndefined()
        && inserted.isArray() && preserved.isArray() && unavailable.isArray()
        && inserted.toArray().size()+preserved.toArray().size()+unavailable.toArray().size()==total_;
    confirmed_=publicSource_?publicReceipt(exit==QProcess::NormalExit && code==0
        && !faulted_ && buffer_.isEmpty() && terminal_["worker_closed"]==QJsonValue(true)):
        translationChapter_?translationReceipt(receipt):cancelled_ || saved;
    renderTerminal();
    reportTranslationTask(!confirmed_?TaskState::Held:cancelled_?TaskState::Stopped:TaskState::Success,
        confirmed_&&!cancelled_?"Результат подтверждён и сохранён; текущая связь не измерялась":
            "Текущая связь не измерялась",confirmed_?(cancelled_?0:1):-1);
    stop_->setEnabled(false);
    close_->setEnabled(true);
}

bool CollectionDialog::translationReceipt(bool receipt) {
    const bool owned=receipt && terminal_["job_kind"]=="translation" &&
        terminal_["chapter_index"].toInteger()==translationChapter_ &&
        (liveTranslation_?terminal_["provider_mode"]=="live":terminal_.value("provider_mode").isUndefined());
    cancelled_=owned && stopSent_ && !commitAdmitted_ &&
        terminal_["status"]=="CANCELLED" && terminal_["cancelled"]==QJsonValue(true);
    return cancelled_ || (owned && commitAdmitted_ && !stopSent_ &&
        terminal_.value("cancelled").isUndefined() && terminal_["status"]=="DATABASE_SAVED" &&
        terminal_["revision_id"].toInteger()>0 &&
        QRegularExpression("^[0-9a-f]{64}$").match(terminal_["source_hash"].toString()).hasMatch());
}

void CollectionDialog::renderTerminal() {
    if (publicSource_) { renderPublicTerminal(); return; }
    if (translationChapter_ && cancelled_) status_->setText("Отменено: очередь сохранена, перевод не записан");
    else if (translationChapter_ && confirmed_) status_->setText("Готово: перевод сохранён в SQLite");
    else if (cancelled_) status_->setText("Отменено: браузер закрыт, главы не записаны");
    else if (confirmed_) status_->setText(QString("Готово: добавлено %1, сохранено прежних %2, недоступно %3")
        .arg(terminal_["inserted"].toArray().size()).arg(terminal_["preserved"].toArray().size())
        .arg(terminal_["unavailable"].toArray().size()));
    else status_->setText("HOLD: завершение не подтверждено; повторный запуск заблокирован");
}

QByteArray CollectionDialog::fixtureDiagnostic() const {
    // Only the explicit disposable test driver exports this evidence.
    const QJsonObject state{{"state",static_cast<int>(process_.state())},
        {"exit_code",exitCode_},{"exit_status",static_cast<int>(exitStatus_)},
        {"last",last_},{"total",total_},{"stop_requested",stopRequested_},
        {"stop_sent",stopSent_},{"commit_admitted",commitAdmitted_},
        {"finished",finished_},{"faulted",faulted_},{"confirmed",confirmed_},
        {"status",status_->text()},{"terminal",terminal_}};
    return QJsonDocument(state).toJson(QJsonDocument::Indented)+
        "\ncollector stderr (bounded):\n"+errors_;
}
