//! Account-scoped read-only remote TOC synchronization.
#include "rulate_sync_dialog.h"
#include <QCloseEvent>
#include <QDateTime>
#include <QDialog>
#include <QFileDialog>
#include <QFileInfo>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QLabel>
#include <QMessageBox>
#include <QProcess>
#include <QPushButton>
#include <QVBoxLayout>

namespace {
class SyncDialog final : public QDialog {
public:
    SyncDialog(const QString &program,const QStringList &args,qint64 project,QWidget *parent)
        : QDialog(parent),project_(project) {
        setObjectName("rulate_toc_sync_dialog");
        setWindowTitle("Оглавление Rulate");
        auto *layout=new QVBoxLayout(this);
        status_=new QLabel("Проверка аккаунта и полного оглавления…");
        status_->setWordWrap(true);
        status_->setTextFormat(Qt::PlainText);
        layout->addWidget(status_);
        stop_=new QPushButton("Остановить");
        layout->addWidget(stop_);
        connect(stop_,&QPushButton::clicked,this,&SyncDialog::reject);
        connect(&process_,&QProcess::started,this,[this]{
            const QJsonObject request{{"consent","SYNC_RULATE_TOC_ONLY"},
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

    void reject() override {
        if (closed_) { QDialog::reject(); return; }
        stopped_=true;
        status_->setText("Остановка. Ожидается закрытие браузера…");
        stop_->setEnabled(false);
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
        if (buffer_.size()>65536) { fault(); buffer_.clear(); return; }
        qsizetype end;
        while ((end=buffer_.indexOf('\n'))>=0 && !failed_) {
            const auto row=QJsonDocument::fromJson(buffer_.left(end)).object();
            buffer_.remove(0,end+1);
            if (row["event"]=="sync_toc" && !admitted_ && terminal_.isEmpty()
                && row["done"].toInteger(-1)==0 && row["total"].toInteger(-1)==1) {
                if (!stopped_) {
                    admitted_=true;
                    if (process_.write("continue\n")!=9) fault();
                }
            } else if (row["event"]=="sync_finished" && terminal_.isEmpty()
                && row["project"].toInteger(-1)==project_) terminal_=row;
            else fault();
        }
    }
    void finished(int code,QProcess::ExitStatus exit) {
        consume();
        closed_=true;
        const auto result=terminal_["result"].toObject();
        const auto count=result["chapters"].toInteger(-1);
        const bool ok=!failed_ && buffer_.isEmpty() && code==0
            && exit==QProcess::NormalExit && admitted_ && terminal_["status"]=="SETTLED"
            && count>=0 && result["removed"].isArray() && result["removed"].toArray().isEmpty()
            && result["released"].toInteger(-1)==0;
        status_->setText(ok?QString("Оглавление обновлено. Глав: %1. Ничего не удалено.").arg(count):
            "Сверка не подтверждена. Проверьте аккаунт и профиль, полноту оглавления и локальные данные. "
            "Автоматическое удаление отключено.");
        stop_->setText("Закрыть");
        stop_->setEnabled(true);
    }
    qint64 project_;
    QProcess process_;
    QByteArray buffer_;
    QJsonObject terminal_;
    QLabel *status_=nullptr;
    QPushButton *stop_=nullptr;
    bool closed_=false,failed_=false,stopped_=false,admitted_=false;
};
}

bool runRulateTocSync(const QString &program,const QStringList &scope,qint64 project,QWidget *parent) {
    if (program.isEmpty() || scope.size()!=3 || project<=0) return false;
    if (QMessageBox::question(parent,"Синхронизация Rulate",
        "Прочитать оглавление выбранной книги через сохранённый аккаунт и обновить локальный список? "
        "Главы на сайте не изменяются. Удаление локальных записей запрещено.",
        QMessageBox::Yes|QMessageBox::No,QMessageBox::No)!=QMessageBox::Yes) return false;
    const auto driver=QFileDialog::getOpenFileName(parent,"Выберите доверенный ChromeDriver");
    if (!QFileInfo(driver).isAbsolute() || !QFileInfo(driver).isFile()) return false;
    auto args=scope;
    args.prepend("--rulate-sync-toc");
    args.append(driver);
    SyncDialog dialog(program,args,project,parent);
    dialog.exec();
    return true;
}
