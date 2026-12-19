//! Ordered progress and terminal verification for the owned native auto-mode worker.
#include "automation_job.h"
#include <QCloseEvent>
#include <QDateTime>
#include <QJsonArray>
#include <QJsonDocument>
#include <QLabel>
#include <QProcess>
#include <QProgressBar>
#include <QPushButton>
#include <QVBoxLayout>

namespace {
class Job final : public QDialog {
public:
    Job(const QString &program,const QStringList &args,qint64 run,const QJsonObject &review,QWidget *parent)
        :QDialog(parent),run_(run),review_(review),books_(review["books"].toArray()) {
        setObjectName("native_auto_job");
        setWindowTitle("Авторежим — очередь Rulate");
        setMinimumWidth(500);
        auto *layout=new QVBoxLayout(this);
        status_=new QLabel("Проверяется сохранённая очередь и создаётся резервная копия…");
        status_->setWordWrap(true);
        status_->setTextFormat(Qt::PlainText);
        layout->addWidget(status_);
        progress_=new QProgressBar;
        progress_->setRange(0,books_.size());
        layout->addWidget(progress_);
        stop_=new QPushButton("Остановить");
        layout->addWidget(stop_);
        connect(stop_,&QPushButton::clicked,this,&Job::reject);
        connect(&process_,&QProcess::started,this,[this]{
            const QJsonObject request{{"run",run_},{"first_project",books_.first().toObject()["project"]},
                {"expected",review_["fingerprint"]},{"consent","RUN_REVIEWED_NATIVE_AUTO_QUEUE"},
                {"now",QDateTime::currentDateTime().toString("yyyy-MM-dd'T'HH:mm:ss")}};
            const auto payload=QJsonDocument(request).toJson(QJsonDocument::Compact)+'\n';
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
        status_->setText("Остановка. Ожидается подтверждение сохранённых глав и закрытие браузера.");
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
    }
    void consume() {
        buffer_+=process_.readAllStandardOutput();
        if (buffer_.size()>262144) { buffer_.clear(); fault(); return; }
        qsizetype end;
        while ((end=buffer_.indexOf('\n'))>=0 && !failed_) {
            const auto value=QJsonDocument::fromJson(buffer_.left(end)).object();
            buffer_.remove(0,end+1);
            event(value);
        }
    }
    void event(const QJsonObject &value) {
        if (!terminal_.isEmpty()) { fault(); return; }
        const auto kind=value["event"].toString();
        if (kind=="auto_admit" && !admitted_ && value["done"].toInteger(-1)==0
            && value["total"].toInteger(-1)==books_.size()) {
            if (!stopped_) {
                admitted_=true;
                if (process_.write("continue\n")!=9) fault();
            }
            return;
        }
        if (value["run"].toInteger(-1)!=run_) { fault(); return; }
        if (kind=="auto_finished") { terminal_=value; return; }
        if (!admitted_ || completed_>=books_.size()) { fault(); return; }
        const auto book=books_[completed_].toObject();
        if (value["project"]!=book["project"]) { fault(); return; }
        const auto pending=book["pending"].toArray().size();
        if (kind=="auto_book" && !inBook_ && value["position"].toInteger(-1)==completed_+1
            && value["total"].toInteger(-1)==books_.size()) {
            inBook_=true;
            bookSaved_=0;
            status_->setText(QString("Книга %1 из %2: %3. Сверка оглавления.")
                .arg(completed_+1).arg(books_.size()).arg(book["title"].toString()));
        } else if (kind=="auto_progress" && inBook_
                   && value["done"].toInteger(-1)==bookSaved_+1
                   && value["total"].toInteger(-1)==pending && bookSaved_<pending) {
            ++bookSaved_; ++published_;
            status_->setText(QString("Книга %1: подтверждено %2 из %3 новых глав.")
                .arg(completed_+1).arg(bookSaved_).arg(pending));
        } else if (kind=="auto_book_done" && inBook_ && bookSaved_==pending
                   && value["position"].toInteger(-1)==completed_+1
                   && value["total"].toInteger(-1)==books_.size()) {
            ++completed_;
            inBook_=false;
            progress_->setValue(completed_);
        } else fault();
    }
    void finished(int code,QProcess::ExitStatus exit) {
        if (closed_) return;
        consume();
        closed_=true;
        const auto state=terminal_["status"].toString();
        const bool valid=code==0 && exit==QProcess::NormalExit && !failed_ && buffer_.isEmpty()
            && terminal_["worker_closed"]==QJsonValue(true)
            && terminal_["fingerprint"]==review_["fingerprint"]
            && terminal_["completed"].toInteger(-1)==completed_
            && terminal_["published"].toInteger(-1)==published_
            && ((state=="CANCELLED" && completed_==0 && published_==0 && !admitted_)
                || (admitted_ && (state=="PAUSED" || (state=="COMPLETED" && completed_==books_.size() && !inBook_))));
        uncertain_=!valid && admitted_;
        if (!valid) status_->setText("HOLD: результат или закрытие браузера не подтверждены. Проверьте сохранённый журнал.");
        else if (state=="COMPLETED") status_->setText(QString("Очередь завершена. Книг: %1. Новых глав: %2.")
            .arg(completed_).arg(published_));
        else if (state=="CANCELLED") status_->setText("Запуск отменён до открытия браузера.");
        else status_->setText(QString("Очередь на паузе: %1. Книг: %2, новых глав: %3.")
            .arg(terminal_["stage"].toString()).arg(completed_).arg(published_));
        stop_->setText("Закрыть");
        stop_->setEnabled(true);
    }

    qint64 run_;
    QJsonObject review_,terminal_;
    QJsonArray books_;
    QProcess process_;
    QByteArray buffer_;
    QLabel *status_=nullptr;
    QProgressBar *progress_=nullptr;
    QPushButton *stop_=nullptr;
    int completed_=0,published_=0,bookSaved_=0;
    bool admitted_=false,inBook_=false,stopped_=false,failed_=false,closed_=false,uncertain_=false;
};
}

bool runNativeAutoJob(const QString &program,const QStringList &args,
                      qint64 run,const QJsonObject &review,QWidget *parent,
                      QPointer<QDialog> &active,bool &uncertain) {
    if (active || run<=0 || review["books"].toArray().isEmpty()) return false;
    Job job(program,args,run,review,parent);
    active=&job;
    job.exec();
    active.clear();
    uncertain=job.uncertain();
    return true;
}
