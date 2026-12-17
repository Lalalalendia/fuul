//! Owned sequential Erolate job. Never replay a child after loss of its receipt.
#include "erolate_workspace.h"
#include "rulate_driver_choice.h"
#include <QCloseEvent>
#include <QJsonDocument>
#include <QLabel>
#include <QMessageBox>
#include <QProcess>
#include <QProgressBar>
#include <QPushButton>
#include <QVBoxLayout>

namespace {
class AdJobDialog final : public QDialog {
public:
    AdJobDialog(const QString &program,const QStringList &args,const QJsonObject &request,
                const QJsonArray &tasks,bool batch,QWidget *parent)
        :QDialog(parent),request_(request),tasks_(tasks),batch_(batch) {
        setObjectName("erolate_ad_job");
        setWindowTitle(batch_?"Erolate — размещение рекламы":"Erolate — сверка отправки");
        resize(620,240);
        auto *layout=new QVBoxLayout(this);
        status_=new QLabel("Проверяется утверждённый локальный план…");
        status_->setObjectName("erolate_ad_job_status");
        status_->setTextFormat(Qt::PlainText);
        status_->setWordWrap(true);
        layout->addWidget(status_);
        progress_=new QProgressBar;
        progress_->setRange(0,tasks_.size());
        progress_->setValue(0);
        layout->addWidget(progress_);
        stop_=new QPushButton("Остановить");
        stop_->setAutoDefault(false);
        layout->addWidget(stop_);
        connect(stop_,&QPushButton::clicked,this,&AdJobDialog::reject);
        connect(&process_,&QProcess::started,this,[this]{
            if (stopped_) { process_.closeWriteChannel(); return; }
            const auto payload=QJsonDocument(request_).toJson(QJsonDocument::Compact)+'\n';
            if (process_.write(payload)!=payload.size()) fault();
        });
        connect(&process_,&QProcess::readyReadStandardOutput,this,[this]{consume();});
        connect(&process_,&QProcess::readyReadStandardError,this,[this]{process_.readAllStandardError();});
        connect(&process_,qOverload<int,QProcess::ExitStatus>(&QProcess::finished),
            this,[this](int code,QProcess::ExitStatus exit){finished(code,exit);});
        connect(&process_,&QProcess::errorOccurred,this,[this](QProcess::ProcessError error){
            fault();
            if (error==QProcess::FailedToStart) finished(-1,QProcess::CrashExit);
        });
        process_.start(program,args);
    }

    bool uncertain() const { return uncertain_; }
    void reject() override {
        if (closed_) { QDialog::reject(); return; }
        stopped_=true;
        stop_->setEnabled(false);
        status_->setText("Остановка. Текущая операция может требовать сверки. Ожидается закрытие браузера.");
        process_.closeWriteChannel();
    }
protected:
    void closeEvent(QCloseEvent *event) override {
        if (!closed_) { reject(); event->ignore(); }
        else QDialog::closeEvent(event);
    }
private:
    void fault() {
        failed_=true;
        process_.closeWriteChannel();
        stop_->setEnabled(false);
    }

    bool receipt(const QJsonObject &result,const QJsonObject &task) const {
        const auto action=result["action"].toString();
        return result["status"]=="VERIFIED" && result["link_id"]==request_["link"]
            && result["project_id"]==task["project_id"] && result["chapter_id"]==task["chapter_id"]
            && result["html_hash"].toString().size()==64
            && (!batch_ || result["html_hash"]==task["html_hash"])
            && (action=="create" || action=="replace" || action=="unchanged");
    }

    void advance(const QJsonObject &event) {
        if (!batch_ || !sent_ || saved_>=tasks_.size() || event["done"].toInteger(-1)!=saved_+1
            || event["total"].toInteger(-1)!=tasks_.size()
            || !receipt(event["result"].toObject(),tasks_[saved_].toObject())) {
            fault();
            return;
        }
        ++saved_;
        progress_->setValue(saved_);
        const auto next=saved_<tasks_.size()?tasks_[saved_].toObject():QJsonObject{};
        status_->setText(QString("Подтверждено %1 из %2.").arg(saved_).arg(tasks_.size())
            +(next.isEmpty()?QString(" Закрытие браузера…"):
            QString(" Далее: %1, глава %2").arg(next["project_title"].toString())
                .arg(next["chapter_id"].toInteger())));
    }

    bool terminalScope(const QJsonObject &event) const {
        if (!admitted_ || event["link"]!=request_["link"] || event["worker_closed"]!=true) return false;
        if (batch_) return event["event"]=="erolate_ad_batch_finished"
            && event["fingerprint"]==request_["expected"]
            && event["total"].toInteger(-1)==tasks_.size();
        const auto task=tasks_.first().toObject();
        return event["event"]=="erolate_ad_finished" && event["project"]==task["project_id"]
            && event["chapter"]==task["chapter_id"];
    }

    void consume() {
        buffer_+=process_.readAllStandardOutput();
        if (buffer_.size()>1024*1024) { buffer_.clear(); fault(); return; }
        qsizetype end;
        while (!failed_ && (end=buffer_.indexOf('\n'))>=0) {
            const auto event=QJsonDocument::fromJson(buffer_.left(end)).object();
            buffer_.remove(0,end+1);
            if (!terminal_.isEmpty()) { fault(); return; }
            const auto type=event["event"].toString();
            const auto admit=batch_?"erolate_ad_batch_admit":"erolate_ad_admit";
            if (type==admit && !admitted_ && event["done"]==0 && event["total"].toInteger(-1)==tasks_.size()) {
                admitted_=true;
                if (!stopped_) {
                    sent_=true;
                    if (process_.write("continue\n")!=9) fault();
                    else status_->setText(batch_?"Начато размещение. Результат каждой главы проверяется после перезагрузки.":
                        "Чтение сохранённого фрагмента без повторной отправки.");
                }
            } else if (type=="erolate_ad_batch_progress") advance(event);
            else if (terminalScope(event)) terminal_=event;
            else fault();
        }
    }

    QString resultText() {
        if (batch_) {
            const auto result=terminal_["result"].toObject();
            const auto state=result["status"].toString();
            if (result["saved"].toInteger(-1)!=saved_) return {};
            if (state=="FINISHED" && sent_ && saved_==tasks_.size())
                return QString("Все %1 глав подтверждены.").arg(saved_);
            if (state=="CANCELLED" && !sent_ && saved_==0)
                return "Отменено до запуска браузера.";
            if (state=="STOPPED" && sent_ && saved_<tasks_.size())
                return QString("Остановлено. Подтверждено %1 из %2; оставшиеся главы не отправлялись.").arg(saved_).arg(tasks_.size());
            if (state=="REVIEW_REQUIRED" && sent_ && saved_<tasks_.size()) {
                const auto task=tasks_[saved_].toObject();
                if (result["project"]!=task["project_id"] || result["chapter"]!=task["chapter_id"]) return {};
                return QString("Подтверждено %1 из %2. Глава %3 требует проверки. "
                    "Следующие главы не отправлялись. Не повторяйте неподтверждённое размещение.").arg(saved_)
                    .arg(tasks_.size()).arg(task["chapter_id"].toInteger());
            }
        } else {
            if (terminal_["status"]=="CANCELLED" && !sent_) return "Сверка отменена до запуска браузера.";
            if (terminal_["status"]=="VERIFIED" && sent_ && receipt(terminal_["result"].toObject(),tasks_.first().toObject())) {
                progress_->setValue(1);
                return "Сохранённый фрагмент подтверждён без повторной отправки.";
            }
        }
        return {};
    }

    void finished(int code,QProcess::ExitStatus exit) {
        if (closed_) return;
        consume();
        closed_=true;
        const bool clean=!failed_ && buffer_.isEmpty() && code==0 && exit==QProcess::NormalExit;
        const auto message=clean?resultText():QString();
        uncertain_=batch_ && sent_ && message.isEmpty();
        status_->setText(!message.isEmpty()?message:uncertain_?
            "Итог не подтверждён. Не повторяйте отправку. Перезапустите программу и сверяйте журнал.":
            "Операция не подтверждена. Проверьте выбранный аккаунт, главу и журнал.");
        stop_->setText("Закрыть");
        stop_->setEnabled(true);
        if (stopped_) QDialog::reject();
    }

    QJsonObject request_,terminal_;
    QJsonArray tasks_;
    bool batch_=false;
    QProcess process_;
    QByteArray buffer_;
    QLabel *status_=nullptr;
    QProgressBar *progress_=nullptr;
    QPushButton *stop_=nullptr;
    int saved_=0;
    bool stopped_=false,admitted_=false,sent_=false,failed_=false,closed_=false,uncertain_=false;
};
}

void ErolateWorkspace::runAds(const QJsonObject &plan,const QJsonArray &projects,const QJsonObject &recovery) {
    if (busy_ || closing_ || uncertain_ || plan["link_id"].toInteger()!=link()
        || plan["account"].toInteger()!=owner_ || plan["site_user"].toInteger()<=0) return;
    const bool batch=recovery.isEmpty();
    const auto tasks=batch?plan["tasks"].toArray():QJsonArray{recovery};
    if (tasks.isEmpty() || tasks.size()>5000) return;
    const auto message=batch?
        QString("Разместить проверенные рекламные блоки в %1 главах Rulate? "
        "Платные и отложенные главы из плана также будут обработаны. "
        "При первом неподтверждённом результате операция остановится.").arg(tasks.size()):
        QString("Сверить главу #%1 с сохранённым намерением? "
        "Новых отправок не будет. Старые записи без нативного доказательства потребуют ручной проверки.")
            .arg(recovery["chapter_id"].toInteger());
    if (QMessageBox::question(this,batch?"Подтверждение размещения":"Сверка отправки",message,
        QMessageBox::Yes|QMessageBox::No,QMessageBox::No)!=QMessageBox::Yes || closing_) return;
    const auto driver=chooseRulateDriver(root_,this);
    if (driver.isEmpty() || closing_) return;
    const auto chosen=link();
    QJsonObject request{{"link",chosen}};
    QStringList args;
    if (batch) {
        args=QStringList{"--workspace-erolate-ad-batch",root_,QString::number(owner_),driver};
        request["consent"]="APPLY_REVIEWED_EROLATE_AD_BATCH";
        request["mode"]=plan["mode"];
        request["projects"]=projects;
        request["expected"]=plan["fingerprint"];
    } else {
        args=QStringList{"--workspace-erolate-ad-reconcile",root_,QString::number(owner_),
            QString::number(recovery["project_id"].toInteger()),driver};
        request["consent"]="RECONCILE_EROLATE_AD_READ_ONLY";
        request["chapter"]=recovery["chapter_id"];
    }
    busy_=true;
    controls();
    AdJobDialog dialog(program_,args,request,tasks,batch,this);
    syncJob_=&dialog;
    dialog.exec();
    syncJob_.clear();
    busy_=false;
    uncertain_=dialog.uncertain();
    if (closing_) { QDialog::reject(); return; }
    if (!uncertain_) reload(chosen);
    else status_->setText("Итог не подтверждён. Сначала сверяйте журнал после перезапуска.");
    controls();
}
