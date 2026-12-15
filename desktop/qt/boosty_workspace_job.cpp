//! One owned child with reference proof, a second explicit admission and verified terminal receipt.
#include "boosty_workspace_dialog.h"
#include "rulate_driver_choice.h"
#include <QCloseEvent>
#include <QDateTime>
#include <QFile>
#include <QFileDialog>
#include <QFileInfo>
#include <QJsonArray>
#include <QJsonDocument>
#include <QLabel>
#include <QMessageBox>
#include <QProcess>
#include <QProgressBar>
#include <QPushButton>
#include <QTimeZone>
#include <QVBoxLayout>

namespace {
class Job final : public QDialog {
public:
    Job(const QString &program,const QStringList &args,const QJsonObject &request,
        const QString &action,qint64 account,qint64 project,const QJsonArray &ordered,QWidget *parent)
        :QDialog(parent),request_(request),action_(action),account_(account),project_(project),
         ordered_(ordered),total_(action=="publish"?ordered.size():1) {
        setWindowTitle("Boosty — "+action);
        setObjectName("boosty_workspace_job");
        setMinimumWidth(460);
        auto *layout=new QVBoxLayout(this);
        status_=new QLabel("Проверяется локальный профиль и резервная копия…");
        status_->setTextFormat(Qt::PlainText);
        status_->setWordWrap(true);
        layout->addWidget(status_);
        progress_=new QProgressBar;
        progress_->setRange(0,total_);
        layout->addWidget(progress_);
        begin_=new QPushButton("Подтвердить операцию после проверки");
        begin_->setObjectName("boosty_confirm_after_reference");
        begin_->setEnabled(false);
        begin_->setAutoDefault(false);
        layout->addWidget(begin_);
        stop_=new QPushButton("Остановить / закрыть браузер");
        stop_->setObjectName("boosty_workspace_stop");
        layout->addWidget(stop_);
        connect(begin_,&QPushButton::clicked,this,[this]{
            if (!verified_ || second_ || stopped_ || failed_) return;
            second_=true;
            begin_->setEnabled(false);
            if (process_.write("continue\n")!=9) fault();
        });
        connect(stop_,&QPushButton::clicked,this,&Job::reject);
        connect(&process_,&QProcess::started,this,[this]{
            const auto bytes=QJsonDocument(request_).toJson(QJsonDocument::Compact)+'\n';
            if (process_.write(bytes)!=bytes.size()) fault();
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
        begin_->setEnabled(false);
        stop_->setEnabled(false);
        status_->setText("Остановка; ожидается закрытие браузера и сохранение результата.");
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
        begin_->setEnabled(false);
        process_.closeWriteChannel();
    }

    void consume() {
        buffer_+=process_.readAllStandardOutput();
        if (buffer_.size()>262144) { buffer_.clear(); fault(); return; }
        qsizetype end;
        while ((end=buffer_.indexOf('\n'))>=0 && !failed_) {
            const auto row=QJsonDocument::fromJson(buffer_.left(end)).object();
            buffer_.remove(0,end+1);
            event(row);
        }
    }

    void event(const QJsonObject &row) {
        if (!terminal_.isEmpty()) { fault(); return; }
        const auto kind=row["event"].toString();
        if (kind=="boosty_admit" && !admitted_ && row["done"].toInteger(-1)==0
            && row["total"].toInteger(-1)==total_) {
            if (!stopped_) {
                admitted_=true;
                if (process_.write("continue\n")!=9) fault();
                status_->setText(action_=="profile"?"Открывается отдельный Chrome-профиль…":
                    "Проверяется владелец и существующий отложенный пост…");
            }
        } else if (kind=="boosty_profile_open" && action_=="profile" && admitted_
                   && !opened_ && row["account"].toInteger(-1)==account_) {
            opened_=true;
            if (!stopped_) status_->setText("Войдите вручную в Chrome. Затем нажмите «Закрыть браузер». Вход пока не подтверждён программой.");
        } else if (kind=="boosty_verified" && admitted_ && !verified_
                   && (action_=="publish" || action_=="levels")
                   && row["done"].toInteger(-1)==0 && row["total"].toInteger(-1)==total_) {
            verified_=true;
            if (!stopped_) {
                status_->setText(action_=="publish"?
                    "Контрольный пост и владелец подтверждены. Разрешить реальную выкладку выбранных частей?":
                    "Контрольный пост подтверждён. Разрешить перечитать уровни подписки?");
                begin_->setEnabled(true);
            }
        } else if (kind=="boosty_progress" && second_ && action_=="publish"
                   && position_<total_ && row["total"].toInteger(-1)==total_
                   && row["position"].toInteger(-1)==position_+1
                   && row["id"]==ordered_[position_]) {
            ++position_;
            progress_->setValue(position_);
            status_->setText(QString("Обрабатывается часть %1 из %2. Результат ещё не подтверждён.").arg(position_).arg(total_));
        } else if (kind=="boosty_finished" && row["action"]==action_ && row["account"].toInteger(-1)==account_) {
            terminal_=row;
        } else fault();
    }

    bool publicationReceipt(int &saved) const {
        if (terminal_["project"].toInteger(-1)!=project_ || terminal_["fingerprint"]!=request_["expected"]
            || terminal_["total"].toInteger(-1)!=total_) return false;
        const auto state=terminal_["status"].toString();
        saved=terminal_["saved"].toInt(-1);
        const auto rows=terminal_["result"].toObject()["results"].toArray();
        if (saved<0 || saved>total_ || rows.size()>position_) return false;
        int confirmed=0;
        for (int i=0;i<rows.size();++i) {
            const auto row=rows[i].toObject();
            const auto status=row["status"].toString();
            if (row["id"]!=ordered_[i] || !QStringList{"scheduled","cancelled","failed","uncertain"}.contains(status)
                || (i+1<rows.size() && status!="scheduled")) return false;
            if (status=="scheduled") ++confirmed;
        }
        if (saved!=confirmed) return false;
        if (!second_) return saved==0 && rows.isEmpty()
            && (state=="CANCELLED" || state=="REVIEW_REQUIRED");
        return state=="STOPPED" || state=="REVIEW_REQUIRED"
            || (state=="FINISHED" && saved==total_ && rows.size()==total_);
    }

    void finished(int code,QProcess::ExitStatus exit) {
        if (closed_) return;
        consume();
        closed_=true;
        const auto state=terminal_["status"].toString();
        const auto result=terminal_["result"].toObject();
        bool valid=!failed_ && buffer_.isEmpty() && code==0
            && exit==QProcess::NormalExit && terminal_["worker_closed"]==QJsonValue(true);
        int saved=0;
        if (valid) {
            if (action_=="publish") valid=publicationReceipt(saved);
            else if (action_=="profile") valid=state=="CANCELLED" ||
                (opened_ && state=="PROFILE_CLOSED" && result["authorization_verified"]==QJsonValue(false));
            else if (action_=="verify") valid=state=="CANCELLED" || state=="REVIEW_REQUIRED" ||
                (admitted_ && state=="REFERENCE_VERIFIED" && result["authorization_verified"]==QJsonValue(true));
            else valid=state=="CANCELLED" || state=="REVIEW_REQUIRED" ||
                (second_ && state=="LEVELS_SYNCED" && result["levels"].toInteger(-1)>0);
        }
        uncertain_=!valid && admitted_;
        if (!valid) status_->setText("Результат не подтверждён. Не повторяйте отправку до проверки журнала и профиля.");
        else if (state=="CANCELLED") status_->setText("Отменено. Публикация не выполнялась.");
        else if (state=="PROFILE_CLOSED") status_->setText("Профиль закрыт. Вход не подтверждён; проверьте контрольный пост.");
        else if (state=="REFERENCE_VERIFIED") status_->setText("Владелец и контрольный пост подтверждены. Новых постов нет.");
        else if (state=="LEVELS_SYNCED") status_->setText(QString("Сохранено уровней: %1.").arg(result["levels"].toInteger()));
        else if (action_=="publish") status_->setText(QString("Подтверждена отложка %1 из %2. %3").arg(saved).arg(total_)
            .arg(state=="FINISHED"?"Завершено.":state=="STOPPED"?"Остановлено.":"Требуется сверка; автоматического повтора нет."));
        else status_->setText("Контрольный пост не подтверждён. Изменений на сайте не сделано.");
        begin_->setEnabled(false);
        stop_->setText("Закрыть");
        stop_->setEnabled(true);
    }

    QJsonObject request_,terminal_;
    QString action_;
    qint64 account_,project_;
    QJsonArray ordered_;
    int total_,position_=0;
    QProcess process_;
    QByteArray buffer_;
    QLabel *status_=nullptr;
    QProgressBar *progress_=nullptr;
    QPushButton *begin_=nullptr,*stop_=nullptr;
    bool admitted_=false,verified_=false,second_=false,opened_=false,closed_=false;
    bool failed_=false,stopped_=false,uncertain_=false;
};
}

QJsonObject boostyClock() {
    return {{"timezone",QString::fromUtf8(QTimeZone::systemTimeZoneId())},
            {"now",QDateTime::currentDateTime().toString("yyyy-MM-dd'T'HH:mm:ss")}};
}

QJsonObject chooseBoostyEvidence(QWidget *parent,const QString &creator) {
    const auto path=QFileDialog::getOpenFileName(parent,"Проверенные признаки DOM Boosty",QString(),"JSON (*.json)");
    if (path.isEmpty()) return {};
    const QFileInfo info(path);
    QFile file(path);
    if (!info.isFile() || info.isSymLink() || info.size()<=0 || info.size()>16384 || !file.open(QIODevice::ReadOnly)) return {};
    const auto data=QJsonDocument::fromJson(file.read(16385)).object();
    const QStringList keys{"creator","owner_link","post_root","post_title","post_schedule",
        "reference_url","reference_title","reference_schedule"};
    if (data.size()!=keys.size() || data["creator"]!=creator) {
        QMessageBox::warning(parent,"Boosty","Файл должен относиться к выбранному автору и содержать только признаки проверенного поста.");
        return {};
    }
    for (const auto &key:keys) if (!data[key].isString() || data[key].toString().trimmed().isEmpty()) return {};
    QMessageBox confirm(QMessageBox::Question,"Контрольный пост Boosty",
        QString("Автор: %1\nПост: %2\nДата: %3\nНазвание: %4\n"
            "Используйте только проверенные селекторы владельца и сохранённой даты. "
            "Программа откроет существующий пост без его изменения.").arg(creator,
            data["reference_url"].toString(),data["reference_schedule"].toString(),data["reference_title"].toString()),
        QMessageBox::Yes|QMessageBox::No,parent);
    confirm.setTextFormat(Qt::PlainText);
    confirm.setDefaultButton(QMessageBox::No);
    return confirm.exec()==QMessageBox::Yes?data:QJsonObject{};
}

bool runBoostyWorkspaceJob(const QString &program,const QStringList &args,
    const QJsonObject &request,const QString &action,qint64 account,qint64 project,
    const QJsonArray &ordered,QWidget *parent,QPointer<QDialog> &active,bool &uncertain) {
    if (active) return false;
    Job job(program,args,request,action,account,project,ordered,parent);
    active=&job;
    job.exec();
    active.clear();
    uncertain=job.uncertain();
    return true;
}

bool runBoostyWorkspaceQueue(const QString &program,const QStringList &scope,
    const QJsonObject &selection,const QJsonObject &review,QWidget *parent,
    QPointer<QDialog> &active,bool &uncertain) {
    const auto detail=review["summary"].toObject();
    const auto account=selection["account"].toInteger(-1);
    const auto project=selection["project"].toInteger(-1);
    QJsonArray ordered;
    for (const auto &item:detail["items"].toArray()) ordered.append(item.toObject()["id"]);
    if (scope.size()!=3 || account<=0 || project<=0 || scope[2].toLongLong()!=project
        || detail["account"].toInteger()!=account || detail["site"]!="boosty"
        || review["ready"]!=QJsonValue(true) || ordered.isEmpty() || ordered.size()>32
        || review["fingerprint"].toString().size()!=64) return false;
    const auto evidence=chooseBoostyEvidence(parent,detail["creator"].toString());
    if (evidence.isEmpty()) return false;
    const auto driver=chooseRulateDriver(scope.front(),parent);
    if (driver.isEmpty()) return false;
    if (QMessageBox::question(parent,"Boosty — реальная отложка",
        QString("Автор %1, частей %2. Сначала проверяется контрольный пост. Затем отдельное подтверждение "
                "разрешит реальную отправку утверждённой очереди.").arg(detail["creator"].toString()).arg(ordered.size()),
        QMessageBox::Yes|QMessageBox::No,QMessageBox::No)!=QMessageBox::Yes) return false;
    auto request=boostyClock();
    request["selection"]=selection;
    request["expected"]=review["fingerprint"];
    request["consent"]="PUBLISH_VERIFIED_BOOSTY_QUEUE";
    request["evidence"]=evidence;
    auto args=scope;
    args.prepend("--workspace-boosty-publish");
    args.append(driver);
    return runBoostyWorkspaceJob(program,args,request,"publish",account,project,ordered,parent,active,uncertain);
}
