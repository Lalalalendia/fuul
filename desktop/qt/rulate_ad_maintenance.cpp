//! Exact existing advertisement review and cancellable account-bound worker.
#include "window.h"
#include "rulate_driver_choice.h"
#include <QCloseEvent>
#include <QDialogButtonBox>
#include <QComboBox>
#include <QDoubleSpinBox>
#include <QLineEdit>
#include <QFormLayout>
#include <QListWidget>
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

QJsonObject readReview(const QString &program,QStringList args,const QJsonObject &selection) {
    QProcess process;
    process.start(program,args);
    if (!process.waitForStarted(5000)) return {};
    const auto bytes=wire(selection);
    if (process.write(bytes)!=bytes.size()) { process.kill(); process.waitForFinished(2000); return {}; }
    process.closeWriteChannel();
    if (!process.waitForFinished(60000)) { process.kill(); process.waitForFinished(2000); return {}; }
    if (process.exitCode()!=0 || process.exitStatus()!=QProcess::NormalExit) return {};
    const auto output=process.readAllStandardOutput();
    if (output.size()>8*1024*1024) return {};
    return QJsonDocument::fromJson(output).object();
}

QJsonObject preview(const QString &program,const QStringList &scope,const QJsonObject &selection) {
    auto args=scope;
    args.prepend("--rulate-ads-review");
    return readReview(program,args,selection);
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
        const auto failure=result["failed"].toObject();
        if (settled && !failure.isEmpty())
            status_->setText(status_->text()+QString(" Проект #%1, глава #%2.").arg(failure["project"].toInteger()).arg(failure["chapter"].toInteger()));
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

namespace {
QJsonObject bulkSelection(QWidget *parent,const QJsonArray &owners,const QJsonArray &pool) {
    QDialog dialog(parent);
    dialog.setObjectName("bulk_ads_selection");
    dialog.setWindowTitle("Массовая реклама Rulate");
    dialog.resize(780,570);
    auto *layout=new QVBoxLayout(&dialog);
    auto *hint=new QLabel(QString("Книг для размещения: %1. Выберите от одной до четырёх рекламируемых книг.").arg(owners.size()));
    hint->setWordWrap(true);
    layout->addWidget(hint);
    auto *search=new QLineEdit;
    search->setPlaceholderText("Поиск по названию");
    layout->addWidget(search);
    auto *list=new QListWidget;
    list->setObjectName("bulk_ads_pool");
    list->setSelectionMode(QAbstractItemView::ExtendedSelection);
    layout->addWidget(list,1);
    for (const auto &entry:pool) {
        const auto row=entry.toObject();
        if (row["id"].toInteger()<=0 || row["rulate_book_id"].toInteger()<=0
            || row["ads_excluded"].toInteger()!=0 || row["cover_url"].toString().trimmed().isEmpty()
            || row["title_ru"].toString().trimmed().isEmpty()) continue;
        auto name=row["ad_title"].toString().trimmed();
        if (name.isEmpty()) name=row["title_ru"].toString();
        auto *item=new QListWidgetItem(name,list);
        item->setData(Qt::UserRole,row["id"].toInteger());
        item->setFlags(item->flags()|Qt::ItemIsUserCheckable);
        item->setCheckState(Qt::Unchecked);
    }
    QObject::connect(search,&QLineEdit::textChanged,&dialog,[=](const QString &text){
        for (int i=0;i<list->count();++i)
            list->item(i)->setHidden(!list->item(i)->text().contains(text,Qt::CaseInsensitive));
    });
    auto *form=new QFormLayout;
    auto *position=new QComboBox;
    position->addItem("Первая глава","first");
    position->addItem("Последняя глава","last");
    auto *delay=new QDoubleSpinBox;
    delay->setRange(0,120);
    delay->setDecimals(1);
    delay->setValue(3.0);
    delay->setSuffix(" с");
    form->addRow("Размещение:",position);
    form->addRow("Пауза между книгами:",delay);
    layout->addLayout(form);
    auto *buttons=new QDialogButtonBox(QDialogButtonBox::Ok|QDialogButtonBox::Cancel);
    buttons->button(QDialogButtonBox::Ok)->setText("Проверить план");
    layout->addWidget(buttons);
    const auto collect=[=] {
        QJsonArray ids;
        for (int i=0;i<list->count();++i)
            if (list->item(i)->checkState()==Qt::Checked)
                ids.append(QJsonValue(list->item(i)->data(Qt::UserRole).toLongLong()));
        return ids;
    };
    QObject::connect(list,&QListWidget::itemChanged,&dialog,[=]{
        const auto size=collect().size();
        buttons->button(QDialogButtonBox::Ok)->setEnabled(size>=1 && size<=4);
    });
    buttons->button(QDialogButtonBox::Ok)->setEnabled(false);
    QObject::connect(buttons,&QDialogButtonBox::accepted,&dialog,&QDialog::accept);
    QObject::connect(buttons,&QDialogButtonBox::rejected,&dialog,&QDialog::reject);
    if (dialog.exec()!=QDialog::Accepted) return {};
    const auto ids=collect();
    if (ids.isEmpty() || ids.size()>4) return {};
    return {{"owners",owners},{"advertised",ids},{"position",position->currentData().toString()},
        {"delay_seconds",delay->value()}};
}

bool approveBulk(QWidget *parent,const QJsonObject &review) {
    const auto rows=review["items"].toArray(), skipped=review["skipped"].toArray();
    QDialog dialog(parent);
    dialog.setObjectName("bulk_ads_review");
    dialog.setWindowTitle("Точный план массовой рекламы");
    dialog.resize(900,480);
    auto *layout=new QVBoxLayout(&dialog);
    auto *hint=new QLabel(QString("Будет обработано %1 глав. Пропущено проектов: %2. "
        "Изменяется только рекламный фрагмент; ошибка или отмена остановит весь пакет.").arg(rows.size()).arg(skipped.size()));
    hint->setWordWrap(true);
    layout->addWidget(hint);
    auto *table=new QTableWidget(rows.size()+skipped.size(),4);
    table->setEditTriggers(QAbstractItemView::NoEditTriggers);
    table->setHorizontalHeaderLabels({"Проект","Книга Rulate","Глава","Реклама / причина пропуска"});
    table->horizontalHeader()->setSectionResizeMode(3,QHeaderView::Stretch);
    int index=0;
    for (const auto &entry:rows) {
        const auto row=entry.toObject();
        QStringList cards;
        for (const auto &card:row["cards"].toArray()) cards.append(card.toObject()["title"].toString());
        table->setItem(index,0,new QTableWidgetItem(QString::number(row["owner"].toInteger())));
        table->setItem(index,1,new QTableWidgetItem(QString::number(row["book"].toInteger())));
        table->setItem(index,2,new QTableWidgetItem(row["title"].toString()));
        table->setItem(index++,3,new QTableWidgetItem(cards.join("; ")));
    }
    for (const auto &entry:skipped) {
        const auto row=entry.toObject();
        table->setItem(index,0,new QTableWidgetItem(QString::number(row["project_id"].toInteger())));
        table->setItem(index++,3,new QTableWidgetItem("Пропуск: "+row["reason"].toString()));
    }
    layout->addWidget(table,1);
    auto *buttons=new QDialogButtonBox(QDialogButtonBox::Ok|QDialogButtonBox::Cancel);
    buttons->button(QDialogButtonBox::Ok)->setText("Применить на Rulate");
    buttons->button(QDialogButtonBox::Ok)->setAutoDefault(false);
    buttons->button(QDialogButtonBox::Cancel)->setDefault(true);
    layout->addWidget(buttons);
    QObject::connect(buttons,&QDialogButtonBox::accepted,&dialog,&QDialog::accept);
    QObject::connect(buttons,&QDialogButtonBox::rejected,&dialog,&QDialog::reject);
    return dialog.exec()==QDialog::Accepted;
}
}

void Window::bulkWorkspaceAds() {
    if (!buttons_.value("bulk_ads_button")->isEnabled() || !workspacePublicationMode()
        || !fixtureWritable() || !loaded() || fixtureMode_) return;
    const auto owners=accounts_->selectionModel()->selectedRows(0);
    if (owners.size()!=1) return;
    const auto account=owners.front().data(Qt::UserRole).toLongLong();
    QJsonArray projects;
    for (const auto &row:projects_->selectionModel()->selectedRows(0)) {
        const auto id=row.data(Qt::UserRole).toLongLong();
        if (row.data(Qt::UserRole+1).toBool() && id>0 && !projects.contains(QJsonValue(id)))
            projects.append(QJsonValue(id));
    }
    if (account<=0 || projects.isEmpty() || projects.size()>128) return;
    const QDir root=QFileInfo(backend_.arguments().front()).dir();
    const QStringList scope{root.absolutePath(),QString::number(account)};
    auto args=scope;
    args.prepend("--rulate-ad-settings");
    const auto pool=readReview(backend_.program(),args,{{"action","read"}});
    if (pool["account"].toInteger()!=account || !pool["projects"].isArray()) {
        QMessageBox::warning(this,"Реклама","Не удалось прочитать локальный рекламный пул.");
        return;
    }
    const auto selection=bulkSelection(this,projects,pool["projects"].toArray());
    if (selection.isEmpty()) return;
    args=scope;
    args.prepend("--rulate-bulk-ads-review");
    const auto review=readReview(backend_.program(),args,selection);
    const auto total=review["items"].toArray().size();
    if (review["account"].toInteger()!=account || review["ready"]!=QJsonValue(true)
        || review["fingerprint"].toString().size()!=64 || total<=0 || total>projects.size()) {
        QMessageBox::warning(this,"Реклама","Нет подтверждённого плана. Проверьте оглавления, обложки и незавершённые операции.");
        return;
    }
    if (!approveBulk(this,review)) return;
    const auto driver=chooseRulateDriver(root.absolutePath(),this);
    if (driver.isEmpty()) return;
    args=scope;
    args.prepend("--rulate-bulk-ads");
    args.append(driver);
    collectionActive_=true;
    updateCounters();
    AdJob job(backend_.program(),args,{{"selection",selection},{"expected",review["fingerprint"]},
        {"consent","APPLY_BULK_RULATE_ADS"}},0,total,this);
    collectionJob_=&job;
    job.exec();
    collectionJob_.clear();
    collectionUncertain_=job.uncertain();
    collectionActive_=false;
    choose();
}
