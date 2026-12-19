//! Recorded publication and explicitly approved ordinary Rulate pilot.
#include "window.h"
#include "workspace_legacy_profile.h"
#include "boosty_plan_dialog.h"
#include "boosty_workspace_dialog.h"
#include <QPointer>
#include "rulate_sync_dialog.h"
#include "rulate_driver_choice.h"
#include <QCheckBox>
#include <QCloseEvent>
#include <QComboBox>
#include <QDateTime>
#include <QCoreApplication>
#include <QDir>
#include <QDoubleSpinBox>
#include <QFile>
#include <QFileInfo>
#include <QFileDialog>
#include <QHBoxLayout>
#include <QLineEdit>
#include <QFormLayout>
#include <QJsonDocument>
#include <QListWidget>
#include <QTableWidget>
#include <QHeaderView>
#include <QSignalBlocker>
#include <QHash>
#include <QMessageBox>
#include <QPlainTextEdit>
#include <QRegularExpression>
#include <QSet>
#include <QVBoxLayout>

namespace {
bool marker(const QDir &root,const QString &name,const QByteArray &expected) {
    const QFileInfo path(root.filePath(name));
    QFile file(path.absoluteFilePath());
    return path.isFile() && !path.isSymLink() && path.size()==expected.size()
        && file.open(QIODevice::ReadOnly) && file.read(expected.size()+1)==expected;
}

QJsonObject query(const QString &program,const QStringList &args,const QJsonObject &request={},int timeout=15000) {
    QProcess reader;
    reader.start(program,args);
    if (!reader.waitForStarted(2000)) return {};
    if (!request.isEmpty()) {
        const auto bytes=QJsonDocument(request).toJson(QJsonDocument::Compact)+'\n';
        if (reader.write(bytes)!=bytes.size()) { reader.kill(); reader.waitForFinished(2000); return {}; }
    }
    reader.closeWriteChannel();
    if (!reader.waitForFinished(timeout)) { reader.kill(); reader.waitForFinished(2000); return {}; }
    if (reader.exitStatus()!=QProcess::NormalExit || reader.exitCode()!=0) return {};
    const auto bytes=reader.readAllStandardOutput();
    if (bytes.size()>1024*1024) return {};
    return QJsonDocument::fromJson(bytes).object();
}

class LabDialog final : public QDialog {
public:
    LabDialog(const QString &program,const QStringList &scope,qint64 account,qint64 project,
              qint64 source,const QJsonArray &indexes,QWidget *parent,bool manual=false,
              const QString &liveProgram={})
        : QDialog(parent),program_(program),liveProgram_(liveProgram),scope_(scope),account_(account),project_(project),
          source_(source),indexes_(indexes),manual_(manual) {
        setObjectName(manual_?"publication_workspace":"publication_lab");
        setWindowTitle(manual_?"Rulate / Boosty — подготовка публикации":"Rulate / Boosty — записанная публикация");
        setModal(true);
        resize(720,680);
        auto *root=new QVBoxLayout(this);
        auto *notice=new QLabel(manual_?
            "Rulate: синхронизация оглавления, публикация или продолжение до 32 глав. "
            "Экспорт не отправляет запросов на сайты. Реальная выкладка требует отдельного подтверждения. "
            "Boosty: локальный план, экспорт и выкладка только после проверки реального контрольного поста.":
            "ИСПЫТАТЕЛЬНАЯ КОПИЯ. Запросы на сайты не выполняются. "
            "Полученные идентификаторы имитируются; не переносить эту базу в рабочий профиль.");
        notice->setWordWrap(true);
        root->addWidget(notice);
        auto *form=new QFormLayout;
        site_=new QComboBox;
        site_->setObjectName("pub_lab_site");
        site_->addItem("Rulate","rulate");
        site_->addItem("Boosty","boosty");
        form->addRow("Площадка",site_);
        paid_=new QCheckBox("На подписку");
        paid_->setChecked(true);
        delayed_=new QCheckBox("Отложенная");
        gaps_=new QCheckBox("Разрешить пропуски");
        gaps_->setObjectName("pub_lab_gaps");
        form->addRow(paid_);
        form->addRow(delayed_);
        form->addRow(gaps_);
        adsFree_=new QCheckBox("Реклама в бесплатных главах");
        adsFree_->setObjectName("pub_lab_ads_free");
        adsPaid_=new QCheckBox("Реклама в подписочных главах");
        adsPaid_->setObjectName("pub_lab_ads_paid");
        form->addRow(adsFree_);
        form->addRow(adsPaid_);
        timing_=new QDoubleSpinBox;
        timing_->setRange(0,31536000);
        timing_->setValue(0.5);
        timing_->setSuffix(" с");
        schedule_=new QComboBox;
        schedule_->setObjectName("pub_lab_schedule");
        schedule_->addItem("Фиксированная пауза","fixed");
        schedule_->addItem("Равномерно за период","spread");
        form->addRow("Ритм выкладки",schedule_);
        timing_->setObjectName("pub_lab_timing");
        timing_->setRange(0,3600);
        form->addRow("Пауза, секунд",timing_);
        spread_=new QDoubleSpinBox;
        spread_->setObjectName("pub_lab_spread");
        spread_->setDecimals(2);
        spread_->setRange(0.01,8760);
        spread_->setValue(1);
        spread_->setSuffix(" ч");
        form->addRow("Период",spread_);
        chapterOptions_=new QTableWidget(indexes_.size(),3);
        chapterOptions_->setObjectName("pub_lab_chapter_options");
        chapterOptions_->setHorizontalHeaderLabels({"Глава","Подписка","Отложенная"});
        chapterOptions_->horizontalHeader()->setSectionResizeMode(QHeaderView::Stretch);
        chapterOptions_->verticalHeader()->hide();
        chapterOptions_->setMaximumHeight(155);
        for (int i=0;i<indexes_.size();++i) {
            auto *number=new QTableWidgetItem(QString::number(indexes_.at(i).toInteger()));
            number->setFlags(Qt::ItemIsEnabled);
            chapterOptions_->setItem(i,0,number);
            for (int column=1;column<=2;++column) {
                auto *flag=new QTableWidgetItem;
                flag->setFlags(Qt::ItemIsEnabled|Qt::ItemIsUserCheckable);
                flag->setCheckState(column==1 && paid_->isChecked()?Qt::Checked:Qt::Unchecked);
                chapterOptions_->setItem(i,column,flag);
            }
        }
        form->addRow("Выбранные главы",chapterOptions_);
        owner_=new QComboBox;
        owner_->setObjectName("pub_lab_creator");
        form->addRow("Автор Boosty",owner_);
        posts_=new QListWidget;
        posts_->setObjectName("pub_lab_posts");
        posts_->setMaximumHeight(160);
        form->addRow("Готовые посты",posts_);
        root->addLayout(form);
        check_=new QPushButton("Проверить выбранное");
        check_->setObjectName("pub_lab_check");
        root->addWidget(check_);
        summary_=new QPlainTextEdit;
        summary_->setReadOnly(true);
        summary_->setObjectName("pub_lab_summary");
        root->addWidget(summary_,1);
        status_=new QLabel;
        status_->setWordWrap(true);
        status_->setTextFormat(Qt::PlainText);
        status_->setObjectName("pub_lab_status");
        root->addWidget(status_);
        if (manual_) {
            auto *plan=new QPushButton("Сформировать новые части Boosty…");
            boostyPlan_=plan;
            plan->setObjectName("boosty_plan_open");
            plan->setAutoDefault(false);
            root->addWidget(plan);
            connect(plan,&QPushButton::clicked,this,[this]{
                if (runBoostyPlanDialog(program_,scope_,source_,indexes_,this)) {
                    loadCatalog();
                    site_->setCurrentIndex(site_->findData(QString("boosty")));
                    invalidate();
                    status_->setText("Новые части сохранены в локальную очередь. Выберите посты для экспорта.");
                }
            });
            exportPath_=new QLineEdit;
            exportPath_->setObjectName("publication_export_path");
            exportPath_->setPlaceholderText("Абсолютный путь к новому ZIP");
            auto *browse=new QPushButton("Обзор…");
            auto *row=new QHBoxLayout;
            row->addWidget(exportPath_,1);
            row->addWidget(browse);
            root->addLayout(row);
            connect(browse,&QPushButton::clicked,this,[this]{
                const auto path=QFileDialog::getSaveFileName(this,"Новый пакет публикации",
                    QDir::home().filePath("FUUL-publication.zip"),"ZIP (*.zip)",
                    nullptr,QFileDialog::DontConfirmOverwrite);
                if (!path.isEmpty()) exportPath_->setText(path);
            });
        }
        approve_=new QPushButton(manual_?"Экспорт проверенного пакета":"Утвердить локальное испытание");
        approve_->setObjectName("pub_lab_approve");
        approve_->setAutoDefault(false);
        root->addWidget(approve_);
        if (manual_) {
            syncButton_=new QPushButton("Синхронизировать оглавление Rulate…");
            syncButton_->setObjectName("rulate_sync_toc");
            syncButton_->setAutoDefault(false);
            root->addWidget(syncButton_);
            connect(syncButton_,&QPushButton::clicked,this,[this]{
                if (runRulateTocSync(liveProgram_,scope_,project_,this)) {
                    syncAttempted_=true;
                    invalidate();
                    status_->setText("Сверка завершена. Проверьте план заново; при ошибке откройте журнал.");
                }
            });
            recoveryButton_=new QPushButton("Восстановить потерянный ID главы…");
            recoveryButton_->setObjectName("rulate_recover_id");
            recoveryButton_->setAutoDefault(false);
            root->addWidget(recoveryButton_);
            connect(recoveryButton_,&QPushButton::clicked,this,[this]{
                if (indexes_.size()==1 && runRulateReceiptRecovery(liveProgram_,scope_,project_,source_,
                    indexes_.at(0).toInteger(),chapterFlag(0,1),chapterFlag(0,2),this)) {
                    syncAttempted_=true;
                    invalidate();
                    status_->setText("Проверка восстановления завершена. Закройте окно и обновите план.");
                }
            });
            liveButton_=new QPushButton("Опубликовать / продолжить выбранные главы на Rulate…");
            liveButton_->setObjectName("rulate_live_approve");
            liveButton_->setAutoDefault(false);
            liveButton_->setEnabled(false);
            root->addWidget(liveButton_);
            connect(liveButton_,&QPushButton::clicked,this,[this]{approveLive();});
            boostyLive_=new QPushButton("Поставить выбранные части в отложку Boosty…");
            boostyLive_->setObjectName("boosty_live_approve");
            boostyLive_->setAutoDefault(false);
            boostyLive_->setEnabled(false);
            root->addWidget(boostyLive_);
            connect(boostyLive_,&QPushButton::clicked,this,[this]{approveBoosty();});
        }
        begin_=new QPushButton("Начать испытание");
        begin_->setObjectName("pub_lab_begin");
        begin_->setAutoDefault(false);
        begin_->setEnabled(false);
        root->addWidget(begin_);
        stop_=new QPushButton("Стоп");
        stop_->setObjectName("pub_lab_stop");
        stop_->setEnabled(false);
        root->addWidget(stop_);
        if (manual_) { begin_->hide(); stop_->hide(); }
        close_=new QPushButton("Закрыть");
        close_->setObjectName("pub_lab_close");
        root->addWidget(close_);
        connect(close_,&QPushButton::clicked,this,&LabDialog::reject);
        connect(site_,&QComboBox::currentIndexChanged,this,[this]{setSite();});
        connect(owner_,&QComboBox::currentIndexChanged,this,[this]{fillPosts();invalidate();});
        connect(posts_,&QListWidget::itemChanged,this,[this]{invalidate();});
        connect(paid_,&QCheckBox::toggled,this,[this](bool on){setChapterFlags(1,on);});
        connect(delayed_,&QCheckBox::toggled,this,[this](bool on){setChapterFlags(2,on);});
        connect(gaps_,&QCheckBox::toggled,this,[this]{invalidate();});
        connect(adsFree_,&QCheckBox::toggled,this,[this]{invalidate();});
        connect(adsPaid_,&QCheckBox::toggled,this,[this]{invalidate();});
        connect(chapterOptions_,&QTableWidget::itemChanged,this,[this]{invalidate();});
        connect(schedule_,&QComboBox::currentIndexChanged,this,[this]{setSite();});
        connect(timing_,&QDoubleSpinBox::valueChanged,this,[this]{invalidate();});
        connect(spread_,&QDoubleSpinBox::valueChanged,this,[this]{invalidate();});
        connect(check_,&QPushButton::clicked,this,[this]{review();});
        connect(approve_,&QPushButton::clicked,this,[this]{
            if (manual_) exportReview();
            else approve();
        });
        connect(begin_,&QPushButton::clicked,this,[this]{acknowledge(false);});
        connect(stop_,&QPushButton::clicked,this,[this]{cancel();});
        connect(&process_,&QProcess::started,this,[this]{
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
        loadCatalog();
        setSite();
    }
    bool started() const { return started_ || syncAttempted_; }
    bool uncertain() const { return boostyUncertain_ || (started_ && !confirmed_); }
    void reject() override {
        if (boostyJob_) boostyJob_->reject();
        else if (running_) cancel();
        else QDialog::reject();
    }
protected:
    void closeEvent(QCloseEvent *event) override {
        if (boostyJob_) { boostyJob_->reject(); event->ignore(); }
        else if (running_) { cancel(); event->ignore(); }
        else QDialog::closeEvent(event);
    }
private:
    QStringList args(const QString &mode) const {
        auto result=scope_;
        result.prepend(mode);
        return result;
    }
    void loadCatalog() {
        catalog_=query(program_,args("--catalog"))["posts"].toArray();
        owner_->clear();
        for (const auto &entry:catalog_) {
            const auto row=entry.toObject();
            const auto account=row["account_id"].toInteger();
            if (account>0 && owner_->findData(account)<0)
                owner_->addItem(row["creator_slug"].toString(),account);
        }
        fillPosts();
    }
    void fillPosts() {
        posts_->clear();
        for (const auto &entry:catalog_) {
            const auto row=entry.toObject();
            if (row["account_id"].toInteger()!=owner_->currentData().toLongLong()) continue;
            auto *item=new QListWidgetItem(QString("#%1 %2 · %3 · %4")
                .arg(row["part_number"].toInteger()).arg(row["title"].toString().left(160))
                .arg(row["scheduled_at"].toString(),row["access_mode"].toString()),posts_);
            item->setData(Qt::UserRole,row["id"].toInteger());
            item->setFlags(item->flags()|Qt::ItemIsUserCheckable);
            item->setCheckState(Qt::Unchecked);
        }
    }
    void setChapterFlags(int column,bool checked) {
        const QSignalBlocker block(chapterOptions_);
        for (int i=0;i<chapterOptions_->rowCount();++i)
            chapterOptions_->item(i,column)->setCheckState(checked?Qt::Checked:Qt::Unchecked);
        invalidate();
    }
    bool chapterFlag(int row,int column) const {
        return chapterOptions_->item(row,column)->checkState()==Qt::Checked;
    }
    void setSite() {
        const bool boosty=site_->currentData().toString()=="boosty";
        for (auto *option:{paid_,delayed_,gaps_,adsFree_,adsPaid_}) option->setEnabled(!boosty && !started_);
        const bool spread=schedule_->currentData()=="spread";
        schedule_->setEnabled(!boosty && !started_);
        timing_->setEnabled(!boosty && !started_ && !spread);
        spread_->setEnabled(!boosty && !started_ && spread);
        chapterOptions_->setEnabled(!boosty && !started_);
        if (syncButton_) syncButton_->setEnabled(!boosty && !started_ && !liveProgram_.isEmpty());
        if (recoveryButton_) recoveryButton_->setEnabled(!boosty && !started_ &&
            !liveProgram_.isEmpty() && indexes_.size()==1);
        owner_->setEnabled(boosty && !started_);
        posts_->setEnabled(boosty && !started_);
        invalidate();
    }
    QJsonObject selection() const {
        if (site_->currentData().toString()=="boosty") {
            QJsonArray ids;
            for (int i=0;i<posts_->count();++i)
                if (posts_->item(i)->checkState()==Qt::Checked)
                    ids.append(posts_->item(i)->data(Qt::UserRole).toLongLong());
            if (ids.isEmpty()) return {};
            return {{"site","boosty"},{"request",QJsonObject{{"account",owner_->currentData().toLongLong()},
                {"project",project_},{"posts",ids}}}};
        }
        if (indexes_.isEmpty() || indexes_.size()>256) return {};
        QJsonArray chapters;
        for (int i=0;i<indexes_.size();++i)
            chapters.append(QJsonObject{{"index",indexes_.at(i)},
                {"paid",chapterFlag(i,1)},{"delayed",chapterFlag(i,2)}});
        const bool spread=schedule_->currentData()=="spread";
        return {{"site","rulate"},{"request",QJsonObject{{"account",account_},{"project",project_},
            {"source",source_},{"chapters",chapters},{"allow_gaps",gaps_->isChecked()},
            {"delay_seconds",spread?0.0:timing_->value()},{"spread_seconds",spread?spread_->value()*3600.0:0.0},
            {"ads",QJsonObject{{"free",adsFree_->isChecked()},{"paid",adsPaid_->isChecked()}}}}}};
    }
    void invalidate() {
        if (started_) return;
        reviewed_=QJsonObject{};
        request_=QJsonObject{};
        status_->setProperty("exported",false);
        summary_->clear();
        approve_->setEnabled(false);
        if (liveButton_) liveButton_->setEnabled(false);
        if (boostyLive_) boostyLive_->setEnabled(false);
        check_->setEnabled(!selection().isEmpty());
        status_->setText("План не проверен");
    }
    bool validReview(const QJsonObject &value,const QJsonObject &selection) const {
        const auto detail=value["summary"].toObject();
        const auto request=selection["request"].toObject();
        const auto items=detail["items"].toArray();
        const QRegularExpression hash("^[0-9a-f]{64}$");
        if (!value["ready"].isBool() || !hash.match(value["fingerprint"].toString()).hasMatch()
            || detail["site"]!=selection["site"] || detail["project"]!=request["project"]
            || detail["account"]!=request["account"] || !detail["items"].isArray()) return false;
        if (!value["ready"].toBool()) return true;
        if (items.isEmpty()) return false;
        QSet<qint64> expected;
        if (selection["site"]=="rulate") {
            if (detail["source"]!=request["source"] || detail["allow_gaps"]!=request["allow_gaps"]
                || detail["delay_seconds"]!=request["delay_seconds"]
                || detail["spread_seconds"]!=request["spread_seconds"]
                || detail["ads"].toObject()["options"]!=request["ads"]) return false;
            QHash<qint64,QJsonObject> options;
            for (const auto &row:request["chapters"].toArray()) {
                const auto chapter=row.toObject();
                const auto id=chapter["index"].toInteger();
                if (id<=0 || options.contains(id)) return false;
                options.insert(id,chapter);
                expected.insert(id);
            }
            for (const auto &row:items) {
                const auto item=row.toObject();
                const auto id=item["index"].toInteger();
                const auto approved=options.value(id);
                if (!expected.remove(id) || item["paid"]!=approved["paid"]
                    || item["delayed"]!=approved["delayed"]) return false;
            }
        } else {
            for (const auto &id:request["posts"].toArray()) expected.insert(id.toInteger());
            for (const auto &row:items)
                if (!expected.remove(row.toObject()["id"].toInteger())) return false;
            if (detail["creator"]!=owner_->currentText()) return false;
        }
        return expected.isEmpty();
    }
    void review() {
        invalidate();
        const auto selected=selection();
        if (selected.isEmpty()) return;
        request_={{"selection",selected},{"now",QDateTime::currentDateTime().toString("yyyy-MM-dd'T'HH:mm:ss")}};
        reviewed_=query(program_,args("--review"),request_);
        if (!validReview(reviewed_,selected)) {
            invalidate();
            status_->setText("HOLD: проверка не подтверждена");
            return;
        }
        summary_->setPlainText(QString::fromUtf8(QJsonDocument(reviewed_).toJson(QJsonDocument::Indented)));
        const bool ready=reviewed_["ready"].toBool();
        const bool ads=selected["site"]=="rulate" && (adsFree_->isChecked() || adsPaid_->isChecked());
        approve_->setEnabled(ready && (!manual_ || !ads));
        if (liveButton_) {
            const auto items=reviewed_["summary"].toObject()["items"].toArray();
            liveButton_->setEnabled(ready && !liveProgram_.isEmpty() && selected["site"]=="rulate"
                && !items.isEmpty() && items.size()<=32 && timing_->value()<=3600);
        }
        if (boostyLive_) {
            const auto items=reviewed_["summary"].toObject()["items"].toArray();
            boostyLive_->setEnabled(ready && selected["site"]=="boosty" && !items.isEmpty()
                && items.size()<=32 && !liveProgram_.isEmpty());
        }
        status_->setText(ready?(manual_ && ads?"План проверен. Автоматическая реклама только при реальной выкладке.":
            "План проверен"):"План заблокирован");
    }
    void exportReview() {
        if (!manual_ || !approve_->isEnabled() || !reviewed_["ready"].toBool()) return;
        const auto path=exportPath_->text().trimmed();
        if (!QFileInfo(path).isAbsolute() || QFileInfo(path).suffix()!="zip") {
            status_->setText("Выберите абсолютный путь к новому ZIP.");
            return;
        }
        auto request=request_;
        request["expected"]=reviewed_["fingerprint"];
        request["now"]=QDateTime::currentDateTime().toString("yyyy-MM-dd'T'HH:mm:ss");
        request["destination"]=path;
        request["consent"]="EXPORT_FOR_MANUAL_PUBLICATION_ONLY";
        const auto result=query(program_,args("--workspace-export"),request,60000);
        const auto count=reviewed_["summary"].toObject()["items"].toArray().size();
        if (result["status"]!="MANUAL_PUBLICATION_EXPORTED"
            || result["fingerprint"]!=request["expected"]
            || result["documents"].toInteger(-1)!=count
            || result["remote_requests"]!=QJsonValue(0)
            || result["production_authority"]!=QJsonValue(false)) {
            invalidate();
            status_->setText("Экспорт не подтверждён: проверьте актуальность плана, свободный путь "
                "и поддержку атомарного создания файла на этом диске.");
            return;
        }
        status_->setProperty("exported",true);
        status_->setText(QString("Сохранён архив: %1 документов. Ничего не опубликовано.").arg(count));
    }
    void approveBoosty() {
        if (started_ || boostyJob_ || !boostyLive_ || !boostyLive_->isEnabled()) return;
        const auto selection=request_["selection"].toObject()["request"].toObject();
        if (!runBoostyWorkspaceQueue(liveProgram_,scope_,selection,reviewed_,this,boostyJob_,boostyUncertain_)) return;
        syncAttempted_=true;
        if (boostyUncertain_) { QDialog::accept(); return; }
        loadCatalog();
        invalidate();
        status_->setText("Операция Boosty завершена. Проверьте обновлённую очередь.");
    }
    void approveLive() {
        if (started_ || !liveButton_ || !liveButton_->isEnabled()) return;
        const auto summary=reviewed_["summary"].toObject();
        const auto items=summary["items"].toArray();
        const auto first=items.first().toObject();
        const auto last=items.last().toObject();
        qsizetype paid=0,delayed=0;
        for (const auto &row:items) {
            paid+=row.toObject()["paid"].toBool();
            delayed+=row.toObject()["delayed"].toBool();
        }
        const auto ad=summary["ads"].toObject();
        const auto flags=ad["options"].toObject();
        const auto adText=QString("Реклама: бесплатные — %1, подписочные — %2. Книг в пуле: %3.")
            .arg(flags["free"].toBool()?"да":"нет").arg(flags["paid"].toBool()?"да":"нет")
            .arg(ad["candidates"].toInteger());
        const auto rhythm=summary["spread_seconds"].toDouble()>0
            ?QString("равномерно за %1 ч").arg(summary["spread_seconds"].toDouble()/3600.0)
            :QString("пауза %1 с").arg(summary["delay_seconds"].toDouble());
        QMessageBox consent(QMessageBox::Warning,"Реальная публикация Rulate",
            QString("Книга #%1, пользователь #%2. Глав: %3 (#%4–#%5).\n"
                    "Подписка: %6; отложенные: %7; %8.\n%9\nПроверьте весь утверждённый план.\n"
                    "Будет выполнена настоящая публикация, в том числе повторная загрузка "
                    "текста в незавершённые главы с подтверждённым ID. "
                    "Не запускайте другую выкладку одновременно.")
                .arg(summary["book"].toInteger()).arg(summary["site_user"].toInteger())
                .arg(items.size()).arg(first["index"].toInteger()).arg(last["index"].toInteger())
                .arg(paid).arg(delayed).arg(rhythm).arg(adText),
            QMessageBox::Yes|QMessageBox::No,this);
        consent.setObjectName("rulate_live_consent");
        consent.setTextFormat(Qt::PlainText);
        consent.setDefaultButton(QMessageBox::No);
        if (consent.exec()!=QMessageBox::Yes) return;
        const auto driver=chooseRulateDriver(scope_.front(),this);
        if (driver.isEmpty()) return;
        request_={{"selection",request_["selection"].toObject()["request"]},
                  {"expected",reviewed_["fingerprint"]},{"consent","PUBLISH_RULATE_BATCH"},
                  {"now",QDateTime::currentDateTime().toString("yyyy-MM-dd'T'HH:mm:ss")}};
        live_=true;
        total_=items.size();
        started_=running_=true;
        for (auto *widget:QList<QWidget*>{site_,owner_,posts_,paid_,delayed_,gaps_,timing_,check_,
                                        approve_,close_,liveButton_,boostyLive_,boostyPlan_,exportPath_,syncButton_,recoveryButton_,
                                        schedule_,spread_,chapterOptions_,adsFree_,adsPaid_})
            if (widget) widget->setEnabled(false);
        begin_->setText("Подтвердить реальную публикацию");
        begin_->show();
        stop_->show();
        stop_->setEnabled(true);
        status_->setText("Повторная проверка плана…");
        auto arguments=scope_;
        arguments.prepend("--rulate-publish");
        arguments.append(driver);
        process_.start(liveProgram_,arguments);
    }
    void approve() {
        if (started_ || !approve_->isEnabled() || !reviewed_["ready"].toBool()) return;
        const auto fingerprint=reviewed_["fingerprint"].toString();
        QMessageBox consent(QMessageBox::Warning,"Утверждение испытания",
            "Выполнить проверенный план на изолированной копии?\nSHA-256: "+fingerprint,
            QMessageBox::Yes|QMessageBox::No,this);
        consent.setObjectName("pub_lab_consent");
        consent.setTextFormat(Qt::PlainText);
        consent.setDefaultButton(QMessageBox::No);
        consent.setEscapeButton(QMessageBox::No);
        if (consent.exec()!=QMessageBox::Yes) return;
        request_["expected"]=fingerprint;
        request_["consent"]="RUN_RECORDED_PUBLICATION_ONLY";
        total_=reviewed_["summary"].toObject()["items"].toArray().size();
        started_=running_=true;
        for (auto *widget:QList<QWidget*>{site_,owner_,posts_,paid_,delayed_,gaps_,timing_,check_,approve_,close_,
                                        schedule_,spread_,chapterOptions_,adsFree_,adsPaid_})
            widget->setEnabled(false);
        stop_->setEnabled(true);
        status_->setText("Повторная проверка плана и захват локальной записи…");
        process_.start(program_,args("--events"));
    }
    void fault() {
        faulted_=true;
        begin_->setEnabled(false);
        stop_->setEnabled(false);
        process_.closeWriteChannel();
        status_->setText("HOLD: протокол не подтверждён; ожидается завершение");
    }
    void acknowledge(bool cancel) {
        if (!pending_ || faulted_ || !running_) return;
        pending_=false;
        admitted_=!cancel;
        begin_->setEnabled(false);
        const QByteArray bytes=cancel?"cancel\n":"continue\n";
        if (process_.write(bytes)!=bytes.size()) fault();
    }
    void cancel() {
        if (!running_ || stopped_) return;
        stopped_=true;
        stop_->setEnabled(false);
        begin_->setEnabled(false);
        status_->setText("Остановка…");
        if (pending_) acknowledge(true);
        else if (admitted_ && process_.write("cancel\n")!=7) fault();
    }
    void consume() {
        buffer_+=process_.readAllStandardOutput();
        if (faulted_) { buffer_.clear(); return; }
        if (buffer_.size()>1024*1024) { fault(); return; }
        qsizetype end;
        while ((end=buffer_.indexOf('\n'))>=0 && !faulted_) {
            const auto message=QJsonDocument::fromJson(buffer_.left(end)).object();
            buffer_.remove(0,end+1);
            if (message["event"]=="publish" && !pending_ && !admitted_ && terminal_.isEmpty()
                && message["done"].toInteger(-1)==0 && message["total"].toInteger(-1)==total_) {
                pending_=true;
                if (stopped_) acknowledge(true);
                else { begin_->setEnabled(true); status_->setText(live_?"План подтверждён. Разрешить реальную публикацию?":
                    "План подтверждён. Начните или остановите испытание."); }
            } else if (live_ && message["event"]=="progress" && admitted_ && terminal_.isEmpty()
                && message["total"].toInteger(-1)==total_
                && message["done"].toInteger(-1)==progressCount_+1 && progressCount_<total_) {
                ++progressCount_;
                status_->setText(QString("Подтверждено опубликованных глав: %1 из %2.")
                    .arg(progressCount_).arg(total_));
            } else if (message["event"]=="finished" && !pending_ && terminal_.isEmpty()) {
                terminal_=message;
            } else fault();
        }
    }
    void finished(int code,QProcess::ExitStatus exit) {
        if (!running_) return;
        consume();
        running_=false;
        const auto saved=terminal_["saved"].toInteger(-1);
        const auto state=terminal_["status"].toString();
        confirmed_=code==0 && exit==QProcess::NormalExit && !faulted_ && buffer_.isEmpty()
            && !pending_ && terminal_["job_kind"]=="publication"
            && terminal_["transport"]==(live_?"live-rulate":"recorded")
            && (live_ || terminal_["remote_requests"].toInteger(-1)==0)
            && terminal_["production_authority"]==QJsonValue(false)
            && terminal_["worker_closed"]==QJsonValue(true) && terminal_["fingerprint"]==request_["expected"]
            && terminal_["total"].toInteger(-1)==total_ && saved>=0 && saved<=total_
            && (!live_ || saved==progressCount_)
            && ((state=="CANCELLED" && !admitted_ && stopped_ && saved==0) || (state=="SETTLED" && admitted_));
        summary_->setPlainText(confirmed_?QString::fromUtf8(QJsonDocument(terminal_).toJson(QJsonDocument::Indented)):
            QStringLiteral("HOLD: результат испытания не подтверждён"));
        status_->setProperty("confirmed",confirmed_);
        status_->setProperty("saved",confirmed_?saved:-1);
        if (!confirmed_) {
            status_->setText("HOLD: проверьте локальный журнал и оглавление перед повтором");
        } else if (live_) {
            const auto outcome=terminal_["result"].toObject()["status"].toString();
            const auto prefix=state=="CANCELLED" || outcome=="STOPPED"?"Остановлено. ":
                outcome=="REVIEW_REQUIRED"?"Требуется сверка. ":
                outcome=="FINISHED" && saved==total_?"Завершено. ":"Проверьте результат. ";
            status_->setText(QString(prefix)+QString("Подтверждено опубликованных глав: %1 из %2.")
                .arg(saved).arg(total_));
        } else {
            status_->setText(QString("Записано на испытательной копии: %1 из %2. Запросов на сайты: 0.")
                .arg(saved).arg(total_));
        }
        begin_->setEnabled(false);
        stop_->setEnabled(false);
        close_->setEnabled(true);
    }

    QString program_,liveProgram_;
    QStringList scope_;
    qint64 account_,project_,source_;
    QJsonArray indexes_,catalog_;
    QComboBox *site_=nullptr,*owner_=nullptr;
    QListWidget *posts_=nullptr;
    QCheckBox *paid_=nullptr,*delayed_=nullptr,*gaps_=nullptr;
    QCheckBox *adsFree_=nullptr,*adsPaid_=nullptr;
    QDoubleSpinBox *timing_=nullptr,*spread_=nullptr;
    QComboBox *schedule_=nullptr;
    QTableWidget *chapterOptions_=nullptr;
    QPushButton *check_=nullptr,*approve_=nullptr,*begin_=nullptr,*stop_=nullptr,*close_=nullptr;
    QPushButton *liveButton_=nullptr,*boostyLive_=nullptr,*boostyPlan_=nullptr,*syncButton_=nullptr,*recoveryButton_=nullptr;
    QPointer<QDialog> boostyJob_;
    bool boostyUncertain_=false;
    QPlainTextEdit *summary_=nullptr;
    QLabel *status_=nullptr;
    QLineEdit *exportPath_=nullptr;
    QJsonObject request_,reviewed_,terminal_;
    QProcess process_;
    QByteArray buffer_;
    qsizetype total_=0,progressCount_=0;
    bool manual_=false,live_=false,syncAttempted_=false;
    bool started_=false,running_=false,pending_=false,admitted_=false,stopped_=false,
        faulted_=false,confirmed_=false;
};
}

bool Window::configurePublicationLab(const QString &executor) {
    const QFileInfo file(executor);
    const QDir root=QFileInfo(backend_.arguments().front()).dir();
    if (!file.isAbsolute() || !file.isFile() || file.isSymLink() || fixtureMode_
        || !root.dirName().startsWith("fuul-native-")
        || !marker(root,".fuul-test-profile","disposable\n")
        || !marker(root,".fuul-publication-lab","recorded-publication-only\n")) return false;
    publicationLab_=file.canonicalFilePath();
    return !publicationLab_.isEmpty();
}

bool Window::openPublicationLab(qint64 account,qint64 project,qint64 source,const QJsonArray &indexes,QWidget *parent) {
    if (!publicationLabMode() || !collectionIdle() || !loaded() || fixtureMode_
        || account<=0 || project<=0 || source<=0) return false;
    const auto owners=accounts_->selectionModel()->selectedRows(0);
    if (owners.size()!=1 || owners.front().data(Qt::UserRole).toLongLong()!=account) return false;
    const QDir root=QFileInfo(backend_.arguments().front()).dir();
    if (!marker(root,".fuul-test-profile","disposable\n")
        || !marker(root,".fuul-publication-lab","recorded-publication-only\n")) return false;
    const QStringList scope{root.absolutePath(),QString::number(account),QString::number(project)};
    LabDialog dialog(publicationLab_,scope,account,project,source,indexes,parent);
    collectionActive_=true;
    collectionJob_=&dialog;
    dialog.exec();
    collectionJob_.clear();
    collectionActive_=false;
    collectionUncertain_=dialog.uncertain();
    return dialog.started();
}


void Window::configureWorkspacePublication() {
#ifdef Q_OS_WIN
    const auto name=QStringLiteral("fuul_publication_lab.exe");
#else
    const auto name=QStringLiteral("fuul_publication_lab");
#endif
    const QFileInfo file(QDir(QCoreApplication::applicationDirPath()).filePath(name));
    if (workspaceRegistry_ && managedProfile_ && file.isFile() && !file.isSymLink())
        workspacePublication_=file.canonicalFilePath();
}

bool Window::openWorkspacePublication(qint64 account,qint64 project,qint64 source,
                                     const QJsonArray &indexes,QWidget *parent) {
    if (!workspacePublicationMode() || !collectionIdle() || !loaded() || fixtureMode_
        || account<=0 || project<=0 || source<=0) return false;
    const auto owners=accounts_->selectionModel()->selectedRows(0);
    if (owners.size()!=1 || owners.front().data(Qt::UserRole).toLongLong()!=account) return false;
    const QDir root=QFileInfo(backend_.arguments().front()).dir();
    if (!isLiveWorkspace(root.absolutePath())
        && (!marker(root,".fuul-test-profile","disposable\n")
            || !marker(root,".fuul-workspace-ready","FUUL local workspace v1\n"))) return false;
    const QStringList scope{root.absolutePath(),QString::number(account),QString::number(project)};
    LabDialog dialog(workspacePublication_,scope,account,project,source,indexes,parent,true,backend_.program());
    collectionActive_=true;
    collectionJob_=&dialog;
    dialog.exec();
    collectionJob_.clear();
    collectionActive_=false;
    collectionUncertain_=dialog.uncertain();
    return dialog.started();
}
