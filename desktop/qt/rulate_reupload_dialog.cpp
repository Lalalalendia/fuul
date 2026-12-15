//! Review an existing-ID replacement, then run one owned cancellable browser job.
#include "window.h"
#include "rulate_driver_choice.h"
#include <QCloseEvent>
#include <QDialogButtonBox>
#include <QDir>
#include <QFileDialog>
#include <QFileInfo>
#include <QHeaderView>
#include <QInputDialog>
#include <QJsonDocument>
#include <QMessageBox>
#include <QProcess>
#include <QPushButton>
#include <QTableWidget>
#include <QVBoxLayout>

namespace {
QByteArray wire(const QJsonObject &value) {
    return QJsonDocument(value).toJson(QJsonDocument::Compact)+'\n';
}

QJsonObject readReview(const QString &program,const QStringList &scope,const QJsonObject &selection) {
    auto args=scope;
    args.prepend("--rulate-reupload-review");
    QProcess reader;
    reader.start(program,args);
    if (!reader.waitForStarted(5000)) return {};
    const auto bytes=wire(selection);
    if (reader.write(bytes)!=bytes.size()) { reader.kill(); reader.waitForFinished(2000); return {}; }
    reader.closeWriteChannel();
    if (!reader.waitForFinished(60000)) { reader.kill(); reader.waitForFinished(2000); return {}; }
    if (reader.exitStatus()!=QProcess::NormalExit || reader.exitCode()!=0) return {};
    return QJsonDocument::fromJson(reader.readAllStandardOutput()).object();
}

bool approve(QWidget *parent,const QJsonObject &review) {
    const auto rows=review["items"].toArray();
    QDialog dialog(parent);
    dialog.setObjectName("rulate_reupload_review");
    dialog.setWindowTitle("Подтвердить перевыкладку существующих глав");
    dialog.resize(850,440);
    auto *layout=new QVBoxLayout(&dialog);
    auto *hint=new QLabel(QString("Книга #%1, аккаунт #%2. Глав: %3. "
        "Перед заменой сохраняется локальная резервная копия и проверяется старый текст на сайте. "
        "Подписка и отложка не изменяются; новые главы не создаются. При расхождении работа остановится.")
        .arg(review["book"].toInteger()).arg(review["site_user"].toInteger()).arg(rows.size()));
    hint->setWordWrap(true);
    layout->addWidget(hint);
    auto *table=new QTableWidget(rows.size(),5);
    table->setEditTriggers(QAbstractItemView::NoEditTriggers);
    table->setHorizontalHeaderLabels({"ID Rulate","Старое название","Новое название","Доступ","Отложка"});
    table->horizontalHeader()->setSectionResizeMode(1,QHeaderView::Stretch);
    table->horizontalHeader()->setSectionResizeMode(2,QHeaderView::Stretch);
    for (int i=0;i<rows.size();++i) {
        const auto row=rows.at(i).toObject();
        const QStringList values{QString::number(row["id"].toInteger()),row["old_title"].toString(),
            row["new_title"].toString(),row["paid"].toInteger()!=0?"Подписка":"Бесплатно",
            row["delayed"].toInteger()!=0?"Да: "+row["scheduled_at"].toString():QString("Нет")};
        for (int j=0;j<values.size();++j) table->setItem(i,j,new QTableWidgetItem(values[j]));
    }
    layout->addWidget(table,1);
    auto *buttons=new QDialogButtonBox(QDialogButtonBox::Ok|QDialogButtonBox::Cancel);
    buttons->button(QDialogButtonBox::Ok)->setText("Заменить главы на Rulate");
    buttons->button(QDialogButtonBox::Ok)->setAutoDefault(false);
    buttons->button(QDialogButtonBox::Cancel)->setDefault(true);
    layout->addWidget(buttons);
    QObject::connect(buttons,&QDialogButtonBox::accepted,&dialog,&QDialog::accept);
    QObject::connect(buttons,&QDialogButtonBox::rejected,&dialog,&QDialog::reject);
    return dialog.exec()==QDialog::Accepted;
}

class ReplacementJob final : public QDialog {
public:
    ReplacementJob(const QString &program,const QStringList &args,const QJsonObject &request,
                   qint64 project,int total,QWidget *parent)
        :QDialog(parent),request_(request),project_(project),total_(total) {
        setWindowTitle("Перевыкладка Rulate");
        auto *layout=new QVBoxLayout(this);
        status_=new QLabel("Проверяется утверждённый план…");
        status_->setTextFormat(Qt::PlainText);
        status_->setWordWrap(true);
        layout->addWidget(status_);
        stop_=new QPushButton("Остановить");
        layout->addWidget(stop_);
        connect(stop_,&QPushButton::clicked,this,&ReplacementJob::reject);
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
        status_->setText("Остановка; браузер закрывается после текущей операции.");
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
        if (buffer_.size()>262144) { buffer_.clear(); fault(); return; }
        qsizetype end;
        while ((end=buffer_.indexOf('\n'))>=0 && !failed_) {
            const auto row=QJsonDocument::fromJson(buffer_.left(end)).object();
            buffer_.remove(0,end+1);
            if (row["event"]=="reupload" && terminal_.isEmpty() && !admitted_
                && row["done"].toInteger(-1)==0 && row["total"].toInteger(-1)==total_) {
                if (!stopped_) {
                    admitted_=true;
                    if (process_.write("continue\n")!=9) fault();
                    status_->setText("Проверка старого текста, резервная копия и замена выбранных глав.");
                }
            } else if (row["event"]=="reupload_finished" && terminal_.isEmpty()
                && row["project"].toInteger(-1)==project_
                && row["total"].toInteger(-1)==total_ && row["fingerprint"]==request_["expected"]
                && row["worker_closed"]==QJsonValue(true)) terminal_=row;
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
        const auto rows=result["results"].toArray();
        int saved=0;
        for (const auto &row:rows) if (row.toObject()["status"]=="reuploaded") ++saved;
        const bool cancelled=valid && terminal_["status"]=="CANCELLED" && !admitted_;
        const bool settled=valid && admitted_ && terminal_["status"]=="SETTLED"
            && result["total"].toInteger(-1)==total_ && rows.size()<=total_
            && (state=="STOPPED" || state=="RECONCILIATION_REQUIRED"
                || (state=="FINISHED" && saved==total_));
        uncertain_=!cancelled && !settled && admitted_;
        if (cancelled) status_->setText("Отменено до запуска браузера.");
        else if (settled) status_->setText(QString("Подтверждена замена %1 из %2. %3\nКопия: %4")
            .arg(saved).arg(total_).arg(state=="FINISHED"?"Завершено.":state=="STOPPED"?"Остановлено.":
                "Требуется сверка результата. Не повторяйте замену автоматически.")
            .arg(result["backup"].toString()));
        else status_->setText("Замена не подтверждена. Проверьте журнал и состояние сайта перед повтором.");
        stop_->setText("Закрыть");
        stop_->setEnabled(true);
    }
    QJsonObject request_,terminal_;
    qint64 project_;
    int total_;
    QProcess process_;
    QByteArray buffer_;
    QLabel *status_=nullptr;
    QPushButton *stop_=nullptr;
    bool stopped_=false,closed_=false,admitted_=false,failed_=false,uncertain_=false;
};
}

bool Window::reuploadWorkspaceRulate(qint64 account,qint64 project,const QJsonArray &ids,bool file,QWidget *parent) {
    if (!workspacePublicationMode() || !fixtureWritable() || !loaded() || fixtureMode_
        || account<=0 || project<=0 || ids.isEmpty() || ids.size()>32) return false;
    const auto owners=accounts_->selectionModel()->selectedRows(0);
    if (owners.size()!=1 || owners.front().data(Qt::UserRole).toLongLong()!=account) return false;
    QJsonObject selection{{"ids",ids},{"file",QJsonValue::Null}};
    if (file) {
        const auto path=QFileDialog::getOpenFileName(parent,"Файл для замены выбранных глав",QString(),
            "Перевод (*.txt *.docx *.epub)");
        if (path.isEmpty()) return false;
        selection["file"]=path;
    }
    bool ok=false;
    const auto pause=QInputDialog::getDouble(parent,"Перевыкладка","Пауза между главами (секунд)",1.5,0,3600,1,&ok);
    if (!ok) return false;
    selection["delay_seconds"]=pause;
    const QDir root=QFileInfo(backend_.arguments().front()).dir();
    const QStringList scope{root.absolutePath(),QString::number(account),QString::number(project)};
    const auto review=readReview(backend_.program(),scope,selection);
    const auto fingerprint=review["fingerprint"].toString();
    if (fingerprint.size()!=64 || review["ready"]!=QJsonValue(true)
        || review["account"].toInteger()!=account || review["project"].toInteger()!=project
        || review["items"].toArray().size()!=ids.size()) {
        QMessageBox::warning(parent,"Перевыкладка",
            "План не готов. Сначала соберите старые тексты. Число глав файла должно совпадать с выбором; "
            "связанные переводы должны быть готовы, а неопределённые операции — разрешены.");
        return false;
    }
    if (!approve(parent,review)) return false;
    const auto driver=chooseRulateDriver(root.absolutePath(),parent);
    if (driver.isEmpty()) return false;
    auto args=scope;
    args.prepend("--rulate-reupload");
    args.append(driver);
    collectionActive_=true;
    ReplacementJob job(backend_.program(),args,{{"selection",selection},{"expected",fingerprint},
        {"consent","REUPLOAD_EXISTING_RULATE"}},project,ids.size(),parent);
    collectionJob_=&job;
    job.exec();
    collectionJob_.clear();
    collectionUncertain_=job.uncertain();
    collectionActive_=false;
    return true;
}
