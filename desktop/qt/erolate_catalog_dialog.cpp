//! Explicit read and separate local settlement of a reviewed Erolate catalog.
#include "erolate_workspace.h"
#include "rulate_driver_choice.h"
#include <QCheckBox>
#include <QCloseEvent>
#include <QHeaderView>
#include <QJsonDocument>
#include <QLabel>
#include <QMessageBox>
#include <QProcess>
#include <QPushButton>
#include <QTableWidget>
#include <QVBoxLayout>

namespace {
class CatalogDialog final : public QDialog {
public:
    CatalogDialog(const QString &program,const QStringList &args,qint64 owner,
                  const QJsonObject &request,QWidget *parent)
        :QDialog(parent),owner_(owner),request_(request) {
        setObjectName("erolate_catalog_sync");
        setWindowTitle("Erolate — проверка каталога");
        resize(820,590);
        auto *layout=new QVBoxLayout(this);
        status_=new QLabel("Чтение выбранной страницы статистики через сохранённый профиль…");
        status_->setTextFormat(Qt::PlainText);
        status_->setWordWrap(true);
        layout->addWidget(status_);
        table_=new QTableWidget(0,3);
        table_->setHorizontalHeaderLabels({"ID","Название","Результат"});
        table_->horizontalHeader()->setSectionResizeMode(1,QHeaderView::Stretch);
        table_->setEditTriggers(QAbstractItemView::NoEditTriggers);
        layout->addWidget(table_,1);
        complete_=new QCheckBox("Подтверждаю полный список: отсутствующие активные книги сделать неактивными");
        complete_->setEnabled(false);
        layout->addWidget(complete_);
        save_=new QPushButton("Сохранить проверенный список локально");
        save_->setEnabled(false);
        save_->setAutoDefault(false);
        layout->addWidget(save_);
        stop_=new QPushButton("Отменить");
        layout->addWidget(stop_);
        connect(save_,&QPushButton::clicked,this,[this]{approve();});
        connect(stop_,&QPushButton::clicked,this,&CatalogDialog::reject);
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
        save_->setEnabled(false);
        complete_->setEnabled(false);
        stop_->setEnabled(false);
        status_->setText("Остановка. Ожидается завершение текущего чтения или локальной записи.");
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
        save_->setEnabled(false);
        complete_->setEnabled(false);
        process_.closeWriteChannel();
    }
    bool scope(const QJsonObject &row) const {
        return row["account"].toInteger(-1)==owner_ && row["link"]==request_["link"]
            && row["remote_writes"]==0;
    }
    void approve() {
        if (phase_!=2 || failed_ || stopped_ || !save_->isEnabled()) return;
        full_=complete_->isChecked();
        if (full_ && !complete_->isEnabled()) return;
        phase_=3;
        save_->setEnabled(false);
        complete_->setEnabled(false);
        const QByteArray ack=full_?"complete\n":"merge\n";
        if (process_.write(ack)!=ack.size()) fault();
        process_.closeWriteChannel();
        status_->setText("Сохраняется подтверждённый локальный каталог…");
    }
    void displayRows(const QJsonArray &rows,const QString &state) {
        for (const auto &value:rows) {
            const auto book=value.toObject();
            if (book["book_id"].toInteger()<=0 || book["title"].toString().isEmpty()) { fault(); return; }
            const auto index=table_->rowCount();
            table_->insertRow(index);
            table_->setItem(index,0,new QTableWidgetItem(QString::number(book["book_id"].toInteger())));
            table_->setItem(index,1,new QTableWidgetItem(book["title"].toString()));
            table_->setItem(index,2,new QTableWidgetItem(state));
        }
    }
    void review(const QJsonObject &row) {
        const auto books=row["books"].toArray(),missing=row["missing"].toArray();
        if (!scope(row) || row["user"]!=request_["user"] || row["browser_closed"]!=true
            || !row["complete_allowed"].isBool() || !row["missing"].isArray()
            || books.isEmpty() || books.size()>5000 || missing.size()>5000) { fault(); return; }
        phase_=2;
        count_=books.size();
        if (stopped_) return;
        displayRows(books,"Найдено");
        if (failed_) return;
        displayRows(missing,"Не найдено (по умолчанию сохраняется)");
        if (failed_) return;
        complete_->setEnabled(row["complete_allowed"].toBool());
        save_->setEnabled(true);
        status_->setText(QString("Найдено %1, отсутствует в прочитанном списке %2. "
            "Проверьте названия и владельца списка. По умолчанию прежние книги сохраняются. "
            "Полнота страницы и авторизация автоматически не гарантируются.").arg(count_).arg(missing.size())
            +(complete_->isEnabled()?QString():" Обнаружена постраничная выдача; полная замена запрещена."));
    }
    void consume() {
        buffer_+=process_.readAllStandardOutput();
        if (buffer_.size()>16*1024*1024) { buffer_.clear(); fault(); return; }
        qsizetype end;
        while (!failed_ && (end=buffer_.indexOf('\n'))>=0) {
            const auto row=QJsonDocument::fromJson(buffer_.left(end)).object();
            buffer_.remove(0,end+1);
            if (!terminal_.isEmpty()) { fault(); return; }
            const auto event=row["event"].toString();
            if (event=="erolate_catalog_admit" && phase_==0 && row["done"]==0 && row["total"]==1) {
                phase_=1;
                if (!stopped_ && process_.write("continue\n")!=9) fault();
            } else if (event=="erolate_catalog_review" && phase_==1) review(row);
            else if (event=="erolate_catalog_finished" && scope(row)) terminal_=row;
            else fault();
        }
    }
    void finished(int code,QProcess::ExitStatus exit) {
        if (closed_) return;
        consume();
        closed_=true;
        const bool clean=!failed_ && buffer_.isEmpty() && code==0 && exit==QProcess::NormalExit;
        const bool saved=clean && phase_==3 && terminal_["persisted"]==true
            && terminal_["observed"]==true && terminal_["count"]==count_
            && terminal_["complete"]==full_ && terminal_["status"]==(full_?"CATALOG_SYNCED":"CATALOG_MERGED");
        const bool cancelled=clean && phase_<3 && terminal_["status"]=="CANCELLED"
            && terminal_["persisted"]==false;
        uncertain_=phase_==3 && !saved;
        status_->setText(saved?"Локальный каталог сохранён. На сайте ничего не изменено.":
            cancelled?"Отменено. Локальный каталог не изменён.":
            uncertain_?"Результат записи не подтверждён. Не повторяйте её до сверки базы.":
            "Чтение не подтверждено. Старый каталог сохранён; проверьте профиль и страницу статистики.");
        save_->setEnabled(false);
        complete_->setEnabled(false);
        stop_->setText("Закрыть");
        stop_->setEnabled(true);
        if (stopped_) QDialog::reject();
    }
    qint64 owner_;
    QJsonObject request_,terminal_;
    QProcess process_;
    QByteArray buffer_;
    QLabel *status_=nullptr;
    QTableWidget *table_=nullptr;
    QCheckBox *complete_=nullptr;
    QPushButton *save_=nullptr,*stop_=nullptr;
    int phase_=0,count_=0;
    bool full_=false,stopped_=false,failed_=false,closed_=false,uncertain_=false;
};
}

void ErolateWorkspace::syncCatalog() {
    if (!sync_->isEnabled()) return;
    const auto binding=snapshot_["selected"].toObject()["link"].toObject();
    const auto user=binding["erolate_user_id"].toInteger();
    if (user<=0 || binding["id"].toInteger()!=link()) return;
    if (QMessageBox::question(this,"Прочитать Erolate",
        QString("Открыть страницу статистики пользователя Erolate ID %1 через сохранённый профиль Rulate? "
        "Программа только прочитает каталог. Сохранение найденных книг потребует отдельного подтверждения.").arg(user),
        QMessageBox::Yes|QMessageBox::No,QMessageBox::No)!=QMessageBox::Yes) return;
    if (closing_) return;
    const auto driver=chooseRulateDriver(root_,this);
    if (driver.isEmpty() || closing_) return;
    const auto chosen=link();
    const QJsonObject request{{"consent","READ_REVIEWED_EROLATE_CATALOG"},{"link",chosen},
        {"user",user},{"expected",snapshot_["selected"].toObject()["catalog_revision"]}};
    busy_=true;
    controls();
    CatalogDialog dialog(program_,{"--workspace-erolate-sync",root_,QString::number(owner_),driver},owner_,request,this);
    syncJob_=&dialog;
    dialog.exec();
    syncJob_.clear();
    busy_=false;
    uncertain_=dialog.uncertain();
    if (closing_) { QDialog::reject(); return; }
    if (!uncertain_) reload(chosen);
    else status_->setText("Состояние каталога нужно проверить после перезапуска.");
    controls();
}
