//! Ordinary auto-mode queue and history. Actual site work uses the existing Rulate executor.
#include "window.h"
#include "automation_job.h"
#include "automation_gemini.h"
#include "automation_source.h"
#include "rulate_driver_choice.h"
#include <QApplication>
#include <QCloseEvent>
#include <QComboBox>
#include <QDir>
#include <QDoubleSpinBox>
#include <QFileInfo>
#include <QHeaderView>
#include <QJsonDocument>
#include <QMessageBox>
#include <QPlainTextEdit>
#include <QProgressDialog>
#include <QRegularExpression>
#include <QSignalBlocker>
#include <QTableWidget>
#include <QVBoxLayout>
#include <algorithm>

namespace {
QJsonObject call(QWidget *parent,const QString &program,const QStringList &scope,const QJsonObject &request) {
    QProgressDialog wait("Читается или сохраняется локальная очередь…",QString(),0,0,parent);
    wait.setCancelButton(nullptr);
    wait.setWindowModality(Qt::WindowModal);
    wait.setMinimumDuration(0);
    wait.show();
    auto args=scope;
    args.prepend("--workspace-auto");
    QProcess process;
    process.start(program,args);
    if (!process.waitForStarted(5000)) return {};
    const auto payload=QJsonDocument(request).toJson(QJsonDocument::Compact)+'\n';
    if (process.write(payload)!=payload.size()) {
        process.closeWriteChannel(); process.waitForFinished(-1); return {};
    }
    process.closeWriteChannel();
    while (process.state()!=QProcess::NotRunning) {
        process.waitForFinished(100);
        QApplication::processEvents(QEventLoop::ExcludeUserInputEvents);
    }
    const auto bytes=process.readAllStandardOutput();
    if (process.exitCode()!=0 || process.exitStatus()!=QProcess::NormalExit || bytes.size()>4*1024*1024) return {};
    return QJsonDocument::fromJson(bytes).object();
}
QString phase(const QString &key) {
    if (key=="source_scan") return "Нужно обновить оглавление источника";
    if (key=="source_parse") return "Нужно собрать оригиналы";
    if (key=="translation") return "Нужно перевести главы";
    if (key=="publish") return "Готово к выкладке";
    if (key=="complete") return "Есть локальные подтверждения; сверить Rulate";
    return "Требуется ручная сверка";
}
QString summary(const QJsonObject &review) {
    const auto rows=review["books"].toArray();
    const auto requests=review["request"].toObject()["books"].toArray();
    if (rows.size()!=requests.size()) return {};
    QStringList out;
    for (int i=0;i<rows.size();++i) {
        const auto row=rows[i].toObject(), request=requests[i].toObject();
        out << QString("%1. %2 — главы %3–%4. %5.\nПодтверждено: %6; без оригинала: %7; без перевода: %8; "
            "сверка: %9; готовы: %10. Подписка: %11. Отложка: %12. Пауза: %13 с.\n"
            "Реклама: бесплатные %14; платные %15. Кандидатов: %16.")
            .arg(i+1).arg(row["title"].toString()).arg(request["first"].toInteger())
            .arg(request["last"].toInteger()).arg(phase(row["phase"].toString()))
            .arg(row["confirmed"].toArray().size()).arg(row["missing_source"].toArray().size())
            .arg(row["missing_translation"].toArray().size()).arg(row["needs_review"].toArray().size())
            .arg(row["pending"].toArray().size()).arg(request["paid"].toBool()?"да":"нет")
            .arg(request["delayed"].toBool()?"да":"нет").arg(request["delay_seconds"].toDouble())
            .arg(request["ads"].toObject()["free"].toBool()?"да":"нет")
            .arg(request["ads"].toObject()["paid"].toBool()?"да":"нет")
            .arg(row["ads"].toObject()["candidates"].toInteger());
    }
    return out.join("\n\n");
}

class Manager final : public QDialog {
public:
    Manager(const QString &program,const QStringList &scope,qint64 owner,QWidget *parent)
        :QDialog(parent),program_(program),scope_(scope),owner_(owner) {
        setObjectName("native_auto_manager");
        setWindowTitle("Авторежим — сохранённая очередь книг");
        resize(900,690);
        auto *layout=new QVBoxLayout(this);
        auto *note=new QLabel("Выберите до 8 книг одного аккаунта, по 1–32 главы. "
            "План и журнал сохраняются. Поддерживаемые открытые оригиналы собираются по утверждённому диапазону очереди. "
            "Глоссарий и пакетный перевод выполняются по диапазону очереди с отдельным подтверждением Gemini; "
            "выкладка требует отдельного подтверждения.");
        note->setWordWrap(true);
        layout->addWidget(note);
        table_=new QTableWidget(0,10);
        table_->setObjectName("native_auto_sources");
        table_->setHorizontalHeaderLabels({"В очередь","Книга","Источник","Глав","От","До","Подписка","Отложка","Реклама бесплатных","Реклама платных"});
        table_->horizontalHeader()->setSectionResizeMode(1,QHeaderView::Stretch);
        table_->horizontalHeader()->setSectionResizeMode(2,QHeaderView::Stretch);
        layout->addWidget(table_,1);
        auto *delayLabel=new QLabel("Пауза между главами (секунды)");
        layout->addWidget(delayLabel);
        delay_=new QDoubleSpinBox;
        delay_->setRange(0,3600); delay_->setValue(0.5);
        layout->addWidget(delay_);
        text_=new QPlainTextEdit;
        text_->setObjectName("native_auto_summary");
        text_->setReadOnly(true);
        layout->addWidget(text_,1);
        preview_=new QPushButton("Проверить выбранные диапазоны");
        preview_->setObjectName("native_auto_preview");
        save_=new QPushButton("Сохранить очередь без запросов к сайтам");
        save_->setObjectName("native_auto_save");
        prepare_=new QPushButton("Собрать недостающие оригиналы из очереди");
        prepare_->setObjectName("native_auto_prepare_source");
        glossary_=new QPushButton("Глоссарий первой незавершённой книги…");
        glossary_->setObjectName("native_auto_prepare_glossary");
        translation_=new QPushButton("Пакетный перевод недостающих глав…");
        translation_->setObjectName("native_auto_prepare_translation");
        run_=new QPushButton("Выполнить / возобновить готовую очередь");
        run_->setObjectName("native_auto_run");
        cancel_=new QPushButton("Закрыть сохранённую очередь");
        auto *refresh=new QPushButton("Обновить состояние");
        auto *close=new QPushButton("Закрыть окно");
        for (auto *button:{preview_,save_,prepare_,glossary_,translation_,run_,cancel_,refresh,close}) layout->addWidget(button);
        connect(table_,&QTableWidget::itemChanged,this,[this]{invalidate();});
        connect(delay_,&QDoubleSpinBox::valueChanged,this,[this]{invalidate();});
        connect(preview_,&QPushButton::clicked,this,[this]{review();});
        connect(save_,&QPushButton::clicked,this,[this]{save();});
        connect(prepare_,&QPushButton::clicked,this,[this]{prepareSource();});
        connect(glossary_,&QPushButton::clicked,this,[this]{requestGemini("glossary");});
        connect(translation_,&QPushButton::clicked,this,[this]{requestGemini("translation");});
        connect(run_,&QPushButton::clicked,this,[this]{run();});
        connect(cancel_,&QPushButton::clicked,this,[this]{cancel();});
        connect(refresh,&QPushButton::clicked,this,[this]{reload();});
        connect(close,&QPushButton::clicked,this,&Manager::reject);
        reload();
    }
    bool uncertain() const { return uncertain_; }
    QJsonObject geminiRequest() const { return geminiRequest_; }
    void reject() override {
        if (job_) job_->reject();
        else if (!busy_) QDialog::reject();
    }
protected:
    void closeEvent(QCloseEvent *event) override {
        if (busy_ || job_) { reject(); event->ignore(); }
        else QDialog::closeEvent(event);
    }
private:
    QJsonObject exchange(const QJsonObject &request) {
        busy_=true;
        const auto result=call(this,program_,scope_,request);
        busy_=false;
        return result;
    }
    void invalidate() {
        if (id_>0) return;
        review_=QJsonObject{};
        save_->setEnabled(false);
        text_->setPlainText("Диапазоны не проверены.");
    }
    void reload() {
        const auto data=exchange({{"action","status"}});
        if (!data["catalog"].isArray()) {
            text_->setPlainText("Не удалось прочитать очередь. Изменения не допущены.");
            for (auto *b:{preview_,save_,prepare_,glossary_,translation_,run_,cancel_}) b->setEnabled(false);
            return;
        }
        const auto active=data["active"].toObject();
        id_=active["id"].toInteger();
        const bool blocked=active["blocked"].toBool();
        rows_=data["catalog"].toArray();
        review_=active["review"].toObject();
        const QSignalBlocker guard(table_);
        table_->setRowCount(rows_.size());
        for (int i=0;i<rows_.size();++i) {
            const auto row=rows_[i].toObject();
            const auto count=std::max<qint64>(1,row["toc_count"].toInteger());
            const auto first=std::min(count,std::max<qint64>(1,row["cursor"].toInteger()+1));
            const QStringList values{"",row["title"].toString(),row["source_url"].toString(),
                QString::number(count),QString::number(first),QString::number(std::min(count,first+4)),"","","",""};
            for (int j=0;j<values.size();++j) {
                auto *item=new QTableWidgetItem(values[j]);
                if (j==0 || j==6 || j==7 || j==8 || j==9) {
                    item->setFlags(Qt::ItemIsEnabled|Qt::ItemIsUserCheckable);
                    item->setCheckState(j==6?Qt::Checked:Qt::Unchecked);
                } else if (j!=4 && j!=5) item->setFlags(Qt::ItemIsEnabled|Qt::ItemIsSelectable);
                table_->setItem(i,j,item);
            }
        }
        const bool select=id_==0 && !blocked;
        table_->setEnabled(select); delay_->setEnabled(select);
        preview_->setEnabled(select && !rows_.isEmpty());
        save_->setEnabled(false);
        const auto next=firstPendingAutoBook(review_);
        prepare_->setEnabled(id_>0 && (next["phase"]=="source_scan" || next["phase"]=="source_parse")
            && !next["missing_source"].toArray().isEmpty());
        const bool gemini=id_>0 && next["phase"]=="translation" && !next["missing_translation"].toArray().isEmpty();
        glossary_->setEnabled(gemini);
        translation_->setEnabled(gemini);
        run_->setEnabled(id_>0 && !review_["books"].toArray().isEmpty()
            && (next.isEmpty() || next["phase"]=="publish"));
        cancel_->setEnabled(id_>0);
        if (blocked) text_->setPlainText("Есть незавершённый запуск Python или другого аккаунта. Он не будет изменён.");
        else if (id_>0) text_->setPlainText(QString("Очередь #%1.\n%2").arg(id_).arg(summary(review_)));
        else text_->setPlainText("Выберите книги и проверьте диапазоны.");
    }
    QJsonObject selection() const {
        QJsonArray selected;
        for (int i=0;i<rows_.size();++i) {
            if (table_->item(i,0)->checkState()!=Qt::Checked) continue;
            const auto row=rows_[i].toObject();
            bool a=false,b=false;
            const auto first=table_->item(i,4)->text().toLongLong(&a),last=table_->item(i,5)->text().toLongLong(&b);
            if (!a || !b || first<=0 || last<first || last>1000000 || last-first>=32) return {};
            selected.append(QJsonObject{{"project",row["project"]},{"source",row["source"]},
                {"first",first},{"last",last},{"paid",table_->item(i,6)->checkState()==Qt::Checked},
                {"delayed",table_->item(i,7)->checkState()==Qt::Checked},{"delay_seconds",delay_->value()},
                {"ads",QJsonObject{{"free",table_->item(i,8)->checkState()==Qt::Checked},
                                   {"paid",table_->item(i,9)->checkState()==Qt::Checked}}}});
        }
        if (selected.isEmpty() || selected.size()>8) return {};
        return {{"account",owner_},{"books",selected}};
    }
    void review() {
        invalidate();
        const auto selected=selection();
        if (selected.isEmpty()) return;
        review_=exchange({{"action","preview"},{"selection",selected}});
        const QRegularExpression hash("^[0-9a-f]{64}$");
        if (review_["request"]!=selected || !hash.match(review_["fingerprint"].toString()).hasMatch()) {
            invalidate();
            text_->setPlainText("Проверка отклонена: диапазон, дубликат книги, аккаунт или состояние.");
            return;
        }
        text_->setPlainText(summary(review_));
        save_->setEnabled(!text_->toPlainText().isEmpty());
    }
    void save() {
        if (!save_->isEnabled() || review_["request"]!=selection()) return;
        const auto result=exchange({{"action","save"},{"selection",review_["request"]},
            {"expected",review_["fingerprint"]},{"consent","SAVE_NATIVE_AUTO_QUEUE_ONLY"}});
        if (result["status"]!="SAVED") QMessageBox::warning(this,"Авторежим","Очередь не подтверждена.");
        reload();
    }
    void cancel() {
        if (id_<=0 || QMessageBox::question(this,"Авторежим",
            "Закрыть очередь? Уже сохранённые главы и журнал останутся.",
            QMessageBox::Yes|QMessageBox::No,QMessageBox::No)!=QMessageBox::Yes) return;
        exchange({{"action","cancel"},{"run",id_},{"consent","CANCEL_NATIVE_AUTO_QUEUE_ONLY"}});
        reload();
    }
    void requestGemini(const QString &kind) {
        const auto next=firstPendingAutoBook(review_);
        if (busy_ || job_ || id_<=0 || next["phase"]!="translation"
            || next["missing_translation"].toArray().isEmpty()) return;
        geminiRequest_={{"kind",kind},{"run",id_},{"expected",review_["fingerprint"]},
            {"account",owner_},{"project",next["project"]},{"source",next["source"]}};
        // Release the queue manager before invoking the existing provider UI.
        // Its own worker/consent/close guards remain the sole authority.
        QDialog::accept();
    }
    void prepareSource() {
        if (!prepare_->isEnabled() || busy_ || job_) return;
        busy_=true;
        runQueuedSource(program_,scope_,id_,review_,this,job_,uncertain_);
        busy_=false;
        if (uncertain_) { QDialog::accept(); return; }
        reload();
    }
    void run() {
        if (id_<=0 || review_["books"].toArray().isEmpty()) return;
        const auto first=review_["books"].toArray().first().toObject();
        if (first["phase"]!="publish" && first["phase"]!="complete") {
            QMessageBox::information(this,"Авторежим","Первый проект не готов. Выполните указанный этап в карточке и обновите очередь.");
            return;
        }
        if (QMessageBox::question(this,"Реальная выкладка очереди",
            "Будет выполнена синхронизация Rulate и отправка готовых переводов строго по проверенным диапазонам. "
            "Реклама — только по проверенным флагам и пулу. "
            "Очередь остановится при пропуске, неопределённости или недостающем переводе. Разрешить?",
            QMessageBox::Yes|QMessageBox::No,QMessageBox::No)!=QMessageBox::Yes) return;
        const auto driver=chooseRulateDriver(scope_.front(),this);
        if (driver.isEmpty()) return;
        auto args=scope_; args.prepend("--workspace-auto-run"); args.append(driver);
        runNativeAutoJob(program_,args,id_,review_,this,job_,uncertain_);
        if (uncertain_) { QDialog::accept(); return; }
        reload();
    }
    QString program_;
    QStringList scope_;
    qint64 owner_,id_=0;
    QJsonArray rows_;
    QJsonObject review_,geminiRequest_;
    QTableWidget *table_=nullptr;
    QDoubleSpinBox *delay_=nullptr;
    QPlainTextEdit *text_=nullptr;
    QPushButton *preview_=nullptr,*save_=nullptr,*prepare_=nullptr,*glossary_=nullptr,*translation_=nullptr,
        *run_=nullptr,*cancel_=nullptr;
    QPointer<QDialog> job_;
    bool busy_=false,uncertain_=false;
};

void showHistory(QWidget *parent,const QString &program,const QStringList &scope) {
    const auto data=call(parent,program,scope,{{"action","history"}});
    QDialog dialog(parent);
    dialog.setWindowTitle("Автолог — история нативных очередей");
    dialog.resize(780,520);
    auto *layout=new QVBoxLayout(&dialog);
    auto *runs=new QComboBox;
    for (const auto &value:data["runs"].toArray()) {
        const auto row=value.toObject();
        runs->addItem(QString("#%1 — %2 — %3").arg(row["id"].toInteger())
            .arg(row["status"].toString(),row["created_at"].toString()),row["id"].toInteger());
    }
    layout->addWidget(runs);
    auto *log=new QPlainTextEdit; log->setReadOnly(true); layout->addWidget(log,1);
    const auto refresh=[&]{
        if (runs->currentData().toLongLong()<=0) { log->setPlainText("Нет нативных запусков."); return; }
        const auto result=call(&dialog,program,scope,{{"action","history"},{"run",runs->currentData().toLongLong()}});
        log->setPlainText(QString::fromUtf8(QJsonDocument(result).toJson(QJsonDocument::Indented)));
    };
    QObject::connect(runs,&QComboBox::currentIndexChanged,&dialog,[&]{refresh();});
    refresh();
    dialog.exec();
}
}

void Window::openWorkspaceAutomation() {
    if (!workspaceRegistry_ || !loaded() || !fixtureWritable()) return;
    const auto owners=accounts_->selectionModel()->selectedRows(0);
    if (owners.size()!=1) return;
    const auto owner=owners.front().data(Qt::UserRole).toLongLong();
    if (owner<=0) return;
    const auto root=QFileInfo(backend_.arguments().front()).dir().absolutePath();
    const QStringList scope{root,QString::number(owner)};
    while (loaded() && fixtureWritable()) {
        const auto selected=accounts_->selectionModel()->selectedRows(0);
        if (selected.size()!=1 || selected.front().data(Qt::UserRole).toLongLong()!=owner) break;
        QJsonObject request;
        {
            collectionActive_=true;
            Manager dialog(backend_.program(),scope,owner,this);
            collectionJob_=&dialog;
            dialog.exec();
            collectionJob_.clear();
            collectionActive_=false;
            collectionUncertain_=collectionUncertain_ || dialog.uncertain();
            request=dialog.geminiRequest();
        }
        if (request.isEmpty() || !collectionIdle()) break;
        runQueuedGemini(*this,request,[&]{
            return call(this,backend_.program(),scope,{{"action","prepare_translation"},
                {"run",request["run"]},{"expected",request["expected"]}});
        });
        if (!collectionIdle()) break;
    }
    updateRegistryActions();
}

void Window::openWorkspaceAutomationLog() {
    if (!workspaceRegistry_ || !loaded() || collectionActive_) return;
    const auto owners=accounts_->selectionModel()->selectedRows(0);
    if (owners.size()!=1) return;
    const auto owner=owners.front().data(Qt::UserRole).toLongLong();
    if (owner<=0) return;
    const auto root=QFileInfo(backend_.arguments().front()).dir().absolutePath();
    showHistory(this,backend_.program(),{root,QString::number(owner)});
}
