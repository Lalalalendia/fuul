//! Exact existing advertisement review and cancellable account-bound worker.
#include "window.h"
#include "rulate_driver_choice.h"
#include <QCloseEvent>
#include <QDialogButtonBox>
#include <QDir>
#include <QFileInfo>
#include <QHeaderView>
#include <QInputDialog>
#include <QJsonDocument>
#include <QMessageBox>
#include <QProgressBar>
#include <QTableWidget>
#include <QVBoxLayout>

namespace {
QByteArray wire(const QJsonObject &request) {
    return QJsonDocument(request).toJson(QJsonDocument::Compact)+'\n';
}

QJsonObject preview(const QString &program,const QStringList &scope,const QJsonObject &selection) {
    auto args=scope;
    args.prepend("--rulate-ads-review");
    QProcess process;
    process.start(program,args);
    if (!process.waitForStarted(5000)) return {};
    const auto bytes=wire(selection);
    if (process.write(bytes)!=bytes.size()) { process.kill(); process.waitForFinished(2000); return {}; }
    process.closeWriteChannel();
    if (!process.waitForFinished(60000)) { process.kill(); process.waitForFinished(2000); return {}; }
    if (process.exitCode()!=0 || process.exitStatus()!=QProcess::NormalExit) return {};
    return QJsonDocument::fromJson(process.readAllStandardOutput()).object();
}

bool approve(QWidget *parent,const QJsonObject &review) {
    const auto rows=review["items"].toArray();
    QDialog dialog(parent);
    dialog.setObjectName("rulate_ads_review");
    dialog.setWindowTitle("Проверить размещение рекламы");
    dialog.resize(850,430);
    auto *layout=new QVBoxLayout(&dialog);
    auto *hint=new QLabel(QString("Книга #%1, глав: %2. Будет добавлен или заменён только распознанный рекламный фрагмент. "
        "При неопределённом результате оставшаяся очередь останавливается.").arg(review["book"].toInteger()).arg(rows.size()));
    hint->setWordWrap(true);
    layout->addWidget(hint);
    auto *table=new QTableWidget(rows.size(),3);
    table->setEditTriggers(QAbstractItemView::NoEditTriggers);
    table->setHorizontalHeaderLabels({"ID главы","Глава","Рекламируемые книги"});
    table->horizontalHeader()->setSectionResizeMode(1,QHeaderView::Stretch);
    table->horizontalHeader()->setSectionResizeMode(2,QHeaderView::Stretch);
    for (int i=0;i<rows.size();++i) {
        const auto row=rows.at(i).toObject();
        QStringList cards;
        for (const auto &card:row["cards"].toArray()) cards.append(card.toObject()["title"].toString());
        table->setItem(i,0,new QTableWidgetItem(QString::number(row["id"].toInteger())));
        table->setItem(i,1,new QTableWidgetItem(row["title"].toString()));
        table->setItem(i,2,new QTableWidgetItem(cards.join("; ")));
    }
    layout->addWidget(table,1);
    auto *buttons=new QDialogButtonBox(QDialogButtonBox::Ok|QDialogButtonBox::Cancel);
    buttons->button(QDialogButtonBox::Ok)->setText("Применить рекламу на Rulate");
    buttons->button(QDialogButtonBox::Ok)->setAutoDefault(false);
    buttons->button(QDialogButtonBox::Cancel)->setDefault(true);
    layout->addWidget(buttons);
    QObject::connect(buttons,&QDialogButtonBox::accepted,&dialog,&QDialog::accept);
    QObject::connect(buttons,&QDialogButtonBox::rejected,&dialog,&QDialog::reject);
    return dialog.exec()==QDialog::Accepted;
}

class AdJob final : public QDialog {
public:
    AdJob(const QString &program,const QStringList &args,const QJsonObject &request,
          qint64 project,int total,QWidget *parent)
        :QDialog(parent),request_(request),project_(project),total_(total) {
        setWindowTitle("Обновление рекламы Rulate");
        auto *layout=new QVBoxLayout(this);
        status_=new QLabel("Проверка выбранных глав…");
        status_->setTextFormat(Qt::PlainText);
        status_->setWordWrap(true);
        layout->addWidget(status_);
        progress_=new QProgressBar;
        progress_->setRange(0,total_);
        layout->addWidget(progress_);
        stop_=new QPushButton("Остановить");
        layout->addWidget(stop_);
        connect(stop_,&QPushButton::clicked,this,&AdJob::reject);
        connect(&process_,&QProcess::started,this,[this]{
            const auto payload=wire(request_);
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
        status_->setText("Остановка; ожидается закрытие браузера.");
        stop_->setEnabled(false);
        process_.closeWriteChannel();
    }
protected:
    void closeEvent(QCloseEvent *event) override {
        if (!closed_) { reject(); event->ignore(); }
        else QDialog::closeEvent(event);
    }
private:
    void fault() { failed_=true; process_.closeWriteChannel(); }
    void consume() {
        buffer_+=process_.readAllStandardOutput();
        if (buffer_.size()>262144) { buffer_.clear(); fault(); return; }
        qsizetype end;
        while ((end=buffer_.indexOf('\n'))>=0 && !failed_) {
            const auto row=QJsonDocument::fromJson(buffer_.left(end)).object();
            buffer_.remove(0,end+1);
            if (row["event"]=="ads" && !admitted_ && terminal_.isEmpty()
                && row["done"].toInteger(-1)==0 && row["total"].toInteger(-1)==total_) {
                if (!stopped_) {
                    admitted_=true;
                    if (process_.write("continue\n")!=9) fault();
                }
            } else if (row["event"]=="progress" && admitted_ && terminal_.isEmpty()
                && row["total"].toInteger(-1)==total_ && row["done"].toInteger(-1)==done_+1
                && done_<total_) {
                progress_->setValue(++done_);
                status_->setText(QString("Подтверждено %1 из %2").arg(done_).arg(total_));
            } else if (row["event"]=="ads_finished" && terminal_.isEmpty()
                && row["project"].toInteger(-1)==project_ && row["total"].toInteger(-1)==total_
                && row["fingerprint"]==request_["expected"] && row["worker_closed"]==QJsonValue(true)) terminal_=row;
            else fault();
        }
    }
    void finished(int code,QProcess::ExitStatus exit) {
        if (closed_) return;
        consume();
        closed_=true;
        const bool valid=!failed_ && buffer_.isEmpty() && code==0
            && exit==QProcess::NormalExit && !terminal_.isEmpty();
        const auto result=terminal_["result"].toObject();
        const auto state=result["status"].toString();
        const bool cancelled=valid && !admitted_ && terminal_["status"]=="CANCELLED";
        const bool settled=valid && admitted_ && terminal_["status"]=="SETTLED"
            && result["total"].toInteger(-1)==total_ && result["saved"].toInteger(-1)==done_
            && (state=="STOPPED" || state=="REVIEW_REQUIRED" || (state=="FINISHED" && done_==total_));
        uncertain_=!cancelled && !settled && admitted_;
        status_->setText(cancelled?"Отменено до запуска браузера.":settled?
            QString("Подтверждено %1 из %2. %3").arg(done_).arg(total_).arg(state=="FINISHED"?"Завершено.":
                state=="STOPPED"?"Остановлено.":"Требуется сверка рекламного фрагмента."):
            QString("Результат не подтверждён. Проверьте сайт и локальный журнал перед повтором."));
        stop_->setText("Закрыть");
        stop_->setEnabled(true);
    }
    QJsonObject request_,terminal_;
    qint64 project_;
    int total_,done_=0;
    QProcess process_;
    QByteArray buffer_;
    QLabel *status_=nullptr;
    QProgressBar *progress_=nullptr;
    QPushButton *stop_=nullptr;
    bool stopped_=false,closed_=false,admitted_=false,failed_=false,uncertain_=false;
};
}

bool Window::maintainWorkspaceAds(qint64 account,qint64 project,const QJsonArray &ids,QWidget *parent) {
    if (!workspacePublicationMode() || !fixtureWritable() || !loaded() || fixtureMode_ || account<=0 || project<=0) return false;
    const auto owners=accounts_->selectionModel()->selectedRows(0);
    if (owners.size()!=1 || owners.front().data(Qt::UserRole).toLongLong()!=account) return false;
    const QStringList labels{"Выбранные главы","Устаревшие размещения","Бесплатные главы","Все главы"};
    const QStringList modes{"selected","regen","free","all"};
    bool ok=false;
    const auto label=QInputDialog::getItem(parent,"Обновить рекламу","Главы:",labels,ids.isEmpty()?1:0,false,&ok);
    if (!ok) return false;
    const auto mode=modes.value(labels.indexOf(label));
    if (mode=="selected" && (ids.isEmpty() || ids.size()>32)) {
        QMessageBox::warning(parent,"Реклама","Выберите от 1 до 32 глав.");
        return false;
    }
    const QJsonObject selection{{"mode",mode},{"ids",mode=="selected"?ids:QJsonArray{}},{"delay_seconds",1.5}};
    const QDir root=QFileInfo(backend_.arguments().front()).dir();
    const QStringList scope{root.absolutePath(),QString::number(account),QString::number(project)};
    const auto review=preview(backend_.program(),scope,selection);
    const auto total=review["items"].toArray().size();
    if (review["fingerprint"].toString().size()!=64 || review["ready"]!=QJsonValue(true)
        || review["account"].toInteger()!=account || review["project"].toInteger()!=project || total<=0 || total>32) {
        QMessageBox::warning(parent,"Реклама","Нет готового плана. Проверьте пул, оглавление и неопределённые операции; при необходимости выберите до 32 глав.");
        return false;
    }
    if (!approve(parent,review)) return false;
    const auto driver=chooseRulateDriver(root.absolutePath(),parent);
    if (driver.isEmpty()) return false;
    auto args=scope;
    args.prepend("--rulate-ads");
    args.append(driver);
    collectionActive_=true;
    AdJob job(backend_.program(),args,{{"selection",selection},{"expected",review["fingerprint"]},
        {"consent","APPLY_EXISTING_RULATE_ADS"}},project,total,parent);
    collectionJob_=&job;
    job.exec();
    collectionJob_.clear();
    collectionUncertain_=job.uncertain();
    collectionActive_=false;
    return true;
}
