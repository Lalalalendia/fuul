#include "glossary_generation_job.h"
#include <QCloseEvent>
#include <QJsonArray>
#include <QJsonDocument>
#include <QLabel>
#include <QPushButton>
#include <QVBoxLayout>

GlossaryGenerationJob::GlossaryGenerationJob(const QString &program,const QStringList &args,
        const QJsonObject &plan,QWidget *parent)
    : QDialog(parent),jobId_(plan["job_id"].toString()),
      budget_(plan["selection"].toObject()["max_requests"].toInt()) {
    setObjectName("glossary_generation_job");
    setWindowTitle("Gemini — генерация глоссария");
    setModal(true);
    resize(560,230);
    auto *layout=new QVBoxLayout(this);
    auto *summary=new QLabel(QString("Не более %1 новых запросов за запуск. Каждый требует разрешения.").arg(budget_));
    summary->setWordWrap(true);
    layout->addWidget(summary);
    status_=new QLabel("Проверка источника и сохранённой очереди…");
    status_->setObjectName("glossary_job_status");
    status_->setTextFormat(Qt::PlainText);
    status_->setWordWrap(true);
    layout->addWidget(status_);
    send_=new QPushButton("Разрешить текущий запрос Gemini");
    send_->setObjectName("glossary_send");
    send_->setAutoDefault(false);
    send_->setEnabled(false);
    stop_=new QPushButton("Остановить после текущего запроса");
    stop_->setObjectName("glossary_stop");
    close_=new QPushButton("Закрыть");
    close_->setObjectName("glossary_close");
    close_->setEnabled(false);
    layout->addWidget(send_);
    layout->addWidget(stop_);
    layout->addWidget(close_);
    connect(send_,&QPushButton::clicked,this,[this]{permit(true);});
    connect(stop_,&QPushButton::clicked,this,&GlossaryGenerationJob::stop);
    connect(close_,&QPushButton::clicked,this,&QDialog::accept);
    process_.setProgram(program);
    process_.setArguments(args);
    input_=QJsonDocument(QJsonObject{{"consent","GENERATE_GLOSSARY_WITH_CONFIRMED_REQUESTS"},{"plan",plan}})
        .toJson(QJsonDocument::Compact)+'\n';
    connect(&process_,&QProcess::started,this,[this]{
        if (process_.write(input_)!=input_.size()) fault();
    });
    connect(&process_,&QProcess::readyReadStandardOutput,this,&GlossaryGenerationJob::consume);
    connect(&process_,&QProcess::readyReadStandardError,this,[this]{process_.readAllStandardError();});
    connect(&process_,qOverload<int,QProcess::ExitStatus>(&QProcess::finished),
            this,&GlossaryGenerationJob::complete);
    connect(&process_,&QProcess::errorOccurred,this,[this](QProcess::ProcessError error){
        fault();
        if (error==QProcess::FailedToStart) complete(-1,QProcess::CrashExit);
    });
}

GlossaryGenerationJob::~GlossaryGenerationJob() {
    disconnect(&process_,nullptr,this,nullptr);
    if (process_.state()!=QProcess::NotRunning) {
        process_.closeWriteChannel();
        process_.waitForFinished(60000);
    }
}

void GlossaryGenerationJob::start() {
    reportTask(TaskState::Waiting,"Запросы ещё не разрешены");
    process_.start();
}

void GlossaryGenerationJob::reportTask(TaskState state,const QString &network,int used) {
    if (!taskObserver_) return;
    TaskSnapshot snapshot;
    snapshot.kind="Глоссарий";
    snapshot.executor="Gemini Translator · генерация глоссария";
    snapshot.status=status_->text();
    snapshot.network=network;
    snapshot.state=state;
    snapshot.done=used;
    snapshot.total=budget_;
    snapshot.progressFormat="Запросов %v / лимит %m";
    snapshot.rows.append(TaskRow{"Генерация глоссария",state});
    taskObserver_(snapshot);
}

void GlossaryGenerationJob::reject() {
    if (finished_) QDialog::reject();
    else stop();
}

void GlossaryGenerationJob::closeEvent(QCloseEvent *event) {
    if (!finished_) { stop(); event->ignore(); return; }
    QDialog::closeEvent(event);
}

void GlossaryGenerationJob::stop() {
    if (finished_ || stopping_ || faulted_) return;
    stopping_=true;
    stop_->setEnabled(false);
    send_->setEnabled(false);
    status_->setText("Остановка на границе запроса; очередь сохраняется…");
    reportTask(TaskState::Running,"Остановка запрошена; ожидается результат");
    if (pending_) permit(false);
}

void GlossaryGenerationJob::permit(bool send) {
    if (!pending_ || finished_ || faulted_) return;
    send=send && !stopping_;
    const QByteArray command=send?"continue\n":"cancel\n";
    pending_=false;
    if (send) ++allowed_;
    send_->setEnabled(false);
    if (process_.write(command)!=command.size()) { fault(); return; }
    if (send) {
        status_->setText(QString("Запрос %1 из %2 выполняется; ожидается подтверждённый результат…").arg(allowed_).arg(budget_));
        reportTask(TaskState::Running,"Отправка разрешена; результат ещё не подтверждён");
    }
}

void GlossaryGenerationJob::fault() {
    if (faulted_) return;
    faulted_=true;
    send_->setEnabled(false);
    stop_->setEnabled(false);
    status_->setText("HOLD: результат не подтверждён. Повторять запрос автоматически нельзя.");
    reportTask(TaskState::Held,"Причина не подтверждена; это не обязательно сетевая ошибка");
    process_.closeWriteChannel();
}

void GlossaryGenerationJob::consume() {
    const auto bytes=process_.readAllStandardOutput();
    if (faulted_) return;
    buffer_+=bytes;
    if (buffer_.size()>5*1024*1024) { fault(); return; }
    qsizetype end;
    while ((end=buffer_.indexOf('\n'))>=0 && !faulted_) {
        const auto line=buffer_.left(end);
        buffer_.remove(0,end+1);
        QJsonParseError error;
        const auto doc=QJsonDocument::fromJson(line,&error);
        if (error.error!=QJsonParseError::NoError || !doc.isObject()) { fault(); return; }
        acceptEvent(doc.object());
    }
}

void GlossaryGenerationJob::acceptEvent(const QJsonObject &message) {
    const auto kind=message["event"].toString();
    if (!receipt_.isEmpty() || pending_) { fault(); return; }
    if (kind=="finished") {
        const auto state=message["status"].toString();
        const auto used=message["used"].toInteger(-1);
        if ((state!="GLOSSARY_READY" && state!="GLOSSARY_PAUSED") || used<0 || used>allowed_
            || message["budget"].toInt()!=budget_ || message["job_id"]!=jobId_
            || message["settled"].toInteger(-1)<used || message["worker_closed"]!=true
            || message["production_authority"]!=false || !message["terms"].isArray()) {
            fault(); return;
        }
        receipt_=message;
        send_->setEnabled(false);
        stop_->setEnabled(false);
        return;
    }
    if ((kind!="glossary_discovery" && kind!="glossary_canonization")
        || message["done"].toInteger(-1)!=allowed_ || message["total"].toInt()!=budget_
        || allowed_>=budget_) { fault(); return; }
    pending_=true;
    if (stopping_) { permit(false); return; }
    status_->setText(QString("%1. Запрос %2 из %3. Нажмите «Разрешить», чтобы отправить данные Gemini.")
        .arg(kind=="glossary_discovery"?"Извлечение терминов":"Канонизация терминов").arg(allowed_+1).arg(budget_));
    send_->setEnabled(true);
    reportTask(TaskState::Waiting,"Ожидается разрешение следующего запроса");
}

void GlossaryGenerationJob::complete(int code,QProcess::ExitStatus exit) {
    if (finished_) return;
    consume();
    finished_=true;
    confirmed_=code==0 && exit==QProcess::NormalExit && !faulted_ && !pending_
        && buffer_.isEmpty() && !receipt_.isEmpty();
    if (confirmed_) {
        const auto used=receipt_["used"].toInteger();
        status_->setText(receipt_["status"]=="GLOSSARY_READY"?
            QString("Новых терминов: %1. Запросов за запуск: %2. Закройте окно для проверки результата.")
                .arg(receipt_["terms"].toArray().size()).arg(used):
            QString("Пауза. Запросов за запуск: %1. Подтверждённая очередь сохранена. "
                "Выберите те же главы для продолжения.").arg(used));
    } else {
        receipt_={};
        status_->setText("HOLD: завершение не подтверждено. Сохранённое задание требует проверки.");
    }
    reportTask(!confirmed_?TaskState::Held:receipt_["status"]=="GLOSSARY_READY"?TaskState::Success:TaskState::Stopped,
        confirmed_?QString("Итог исполнителя подтверждён; текущая связь не измерялась"):
            QString("Результат не подтверждён; автоматический повтор запрещён"),
        confirmed_?receipt_["used"].toInt(-1):-1);
    send_->setEnabled(false);
    stop_->setEnabled(false);
    close_->setEnabled(true);
}
