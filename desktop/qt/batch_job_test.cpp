#include "window.h"
#include "project_card.h"
#include "batch_protocol.h"
#include "batch_dialog.h"
#include <QComboBox>
#include <QCryptographicHash>
#include <QJsonDocument>
#include <QTimer>
#include <QListWidget>
#include <QListView>
#include <QSpinBox>
#include <QPlainTextEdit>
#include <QApplication>
#include <QDir>
#include <QElapsedTimer>
#include <QFile>
#include <QTest>
#include <functional>

bool runRetainedTaskScopeTest();
int runLiveBatchExercise(Window &window,ProjectCard *card,QTableWidget *toc,const QString &output);
int runBatchRecoveryExercise(Window &window,ProjectCard *card,QTableWidget *toc,const QString &output);

namespace {
bool await(const std::function<bool()> &predicate,int budget=20000) {
    QElapsedTimer clock;
    clock.start();
    while (!predicate() && clock.elapsed()<budget) QTest::qWait(25);
    return predicate();
}

QJsonObject step(const QString &event,int done) {
    return {{"event",event},{"done",done},{"total",2}};
}

QJsonObject receipt(qint64 chapter,qint64 revision) {
    return {{"status","DATABASE_SAVED"},{"chapter_index",chapter},{"revision_id",revision},
        {"source_hash",QString(64,QChar('a'))},{"production_authority",false}};
}

QJsonObject terminal(const QString &status,const QJsonArray &saved) {
    auto row=step("finished",static_cast<int>(saved.size()));
    row["job_kind"]="translation_batch";
    row["provider_mode"]="replay";
    row["worker_closed"]=true;
    row["production_authority"]=false;
    row["status"]=status;
    row["saved"]=saved;
    return row;
}

bool protocolTest() {
    const QJsonArray chapters{QJsonObject{{"chapter_index",1},{"source_hash",QString(64,QChar('a'))}},
        QJsonObject{{"chapter_index",2},{"source_hash",QString(64,QChar('a'))}}};
    BatchProtocol wrong(chapters,1,false);
    if (wrong.accept(step("commit",0),false)!=BatchProtocol::Fault) return false;
    BatchProtocol p(chapters,2,false);
    if (p.accept(step("translate",0),false)!=BatchProtocol::Continue) return false;
    auto wave=step("wave_joined",0);
    wave["workers_joined"]=2; wave["completed"]=2;
    if (p.accept(wave,false)!=BatchProtocol::NoReply
        || p.accept(step("commit",0),false)!=BatchProtocol::Continue) return false;
    auto saved=step("chapter_saved",1);
    saved["chapter_index"]=1; saved["revision_id"]=7;
    if (p.accept(saved,false)!=BatchProtocol::NoReply || p.saved()!=1
        || p.accept(step("commit",1),true)!=BatchProtocol::Cancel) return false;
    if (p.accept(terminal("BATCH_CANCELLED",QJsonArray{receipt(1,7)}),true)!=BatchProtocol::NoReply
        || !p.confirmed() || !p.cancelled()) return false;
    BatchProtocol bad(chapters,1,false);
    if (bad.accept(terminal("BATCH_COMPLETED",QJsonArray{receipt(1,7),receipt(2,8)}),false)
        !=BatchProtocol::Fault) return false;
    BatchProtocol resumed(chapters,1,true);
    if (resumed.accept(terminal("BATCH_COMPLETED",QJsonArray{receipt(1,7),receipt(2,8)}),false)
        !=BatchProtocol::NoReply || !resumed.confirmed()) return false;
    return resumed.accept(step("translate",1),false)==BatchProtocol::Fault;
}

void select(QTableWidget *toc,int last) {
    toc->clearSelection();
    toc->setRangeSelected(QTableWidgetSelectionRange(0,0,last,toc->columnCount()-1),true);
}

bool quotaExercise(ProjectCard *card) {
    auto *button=card->findChild<QPushButton*>("card_batch_key_review");
    if (!button || !button->isEnabled()) return false;
    bool passed=false;
    QTimer::singleShot(0,card,[&]{
        auto *dialog=qobject_cast<QDialog*>(QApplication::activeModalWidget());
        if (!dialog) return;
        auto *models=dialog->findChild<QComboBox*>("batch_review_model");
        auto *keys=dialog->findChild<QListWidget*>("batch_review_keys");
        auto *workers=dialog->findChild<QSpinBox*>("batch_review_workers");
        auto *calculate=dialog->findChild<QPushButton*>("batch_review_calculate");
        auto *result=dialog->findChild<QPlainTextEdit*>("batch_review_result");
        if (!models || !keys || !workers || !calculate || !result) { dialog->reject(); return; }
        const auto model=models->findData(QString("gemini-2.5-flash"));
        if (model<0) { dialog->reject(); return; }
        models->setCurrentIndex(model);
        int selected=0,blocked=0;
        for (int i=0;i<keys->count();++i) {
            auto *item=keys->item(i);
            if (item->flags().testFlag(Qt::ItemIsUserCheckable)
                && item->flags().testFlag(Qt::ItemIsEnabled)) {
                item->setCheckState(Qt::Checked);
                ++selected;
            } else ++blocked;
        }
        workers->setValue(2);
        calculate->click();
        const bool parallel=result->property("assigned").toInt()==2
            && result->property("peak").toInt()==2;
        workers->setValue(1);
        const bool invalidated=result->property("assigned").toInt()==-1;
        calculate->click();
        const bool capacity=selected==2 && blocked==1 && parallel && invalidated
            && result->property("assigned").toInt()==2 && result->property("peak").toInt()==1;
        auto *prompt=dialog->findChild<QPlainTextEdit*>("batch_review_prompt");
        auto *draftButton=dialog->findChild<QPushButton*>("batch_review_draft");
        if (!prompt || !draftButton || draftButton->isEnabled()) { dialog->reject(); return; }
        prompt->setPlainText("Translate the selected chapters into Russian.");
        if (!draftButton->isEnabled()) { dialog->reject(); return; }
        draftButton->click();
        const auto bytes=result->property("draft_json").toString().toUtf8();
        const auto draft=QJsonDocument::fromJson(bytes).object();
        const auto sha=QString::fromLatin1(QCryptographicHash::hash(bytes,QCryptographicHash::Sha256).toHex());
        const bool exact=!bytes.isEmpty() && result->property("draft_sha256").toString()==sha
            && draft["consent"]=="NOT_APPROVED_FOR_SEND" && draft["model_id"]=="gemini-2.5-flash"
            && draft["chapters"].toArray().size()==2 && draft["workers"].toInteger()==1
            && draft["custom_prompt"]==prompt->toPlainText();
        prompt->appendPlainText("A changed prompt.");
        passed=capacity && exact && result->property("draft_json").toString().isEmpty()
            && result->property("draft_sha256").toString().isEmpty();
        dialog->reject();
    });
    button->click();
    return passed;
}

bool exercise(Window &window,ProjectCard *card,const QString &output,bool cancel) {
    auto *button=card->findChild<QPushButton*>("card_translate_source");
    if (!button || !button->isEnabled()) return false;
    QTest::mouseClick(button,Qt::LeftButton);
    auto *job=static_cast<BatchDialog*>(window.findChild<QDialog*>("translation_batch_job"));
    if (!job || !job->isVisible() || window.collectionIdle()) return false;
    auto *stop=job->findChild<QPushButton*>("batch_stop");
    auto *close=job->findChild<QPushButton*>("batch_close");
    auto *progress=job->findChild<QProgressBar*>("batch_progress");
    if (!stop || !close || !progress || close->isEnabled()) return false;
    if (cancel) {
        QObject::connect(progress,&QProgressBar::valueChanged,job,[stop](int value){
            if (value==1) stop->click();
        });
        if (progress->value()==1) stop->click();
    }
    if (!await([&]{return close->isEnabled();},90000)) return false;
    if (!job->confirmed() || job->cancelled()!=cancel || progress->value()!=(cancel?1:2)) {
        job->grab().save(QDir(output).filePath("batch-failure.png"));
        return false;
    }
    if (!job->grab().save(QDir(output).filePath(cancel?"batch-cancelled.png":"batch-complete.png"))) return false;
    close->click();
    if (!await([&]{return window.collectionIdle() && !window.findChild<QDialog*>("translation_batch_job")
        && card->loaded() && card->sourceLoaded();})) return false;
    auto *tabs=card->findChild<QTabWidget*>("card_tabs");
    auto *tasks=card->findChild<QListView*>("card_tasks_list");
    auto *taskProgress=card->findChild<QProgressBar*>("card_tasks_progress");
    auto *filter=card->findChild<QComboBox*>("card_tasks_filter");
    auto *network=card->findChild<QLabel*>("card_tasks_network");
    auto *status=card->findChild<QLabel*>("card_tasks_status");
    auto *raw=card->findChild<QPlainTextEdit*>("card_log_raw");
    if (!tabs || !tasks || !taskProgress || !filter || !network || !status || !raw) return false;
    tabs->setCurrentIndex(3);
    const bool projected=tasks->model()->rowCount()==2 && taskProgress->value()==(cancel?1:2)
        && taskProgress->maximum()==2 && network->text().contains("сеть не используется")
        && status->text().contains(cancel?"Остановлено":"Готово") &&
        raw->toPlainText().contains(cancel?"Остановлено":"Готово");
    filter->setCurrentIndex(3);
    const bool saved=tasks->model()->rowCount()==(cancel?1:2);
    filter->setCurrentIndex(5);
    const bool stopped=tasks->model()->rowCount()==(cancel?1:0);
    filter->setCurrentIndex(0);
    tabs->setCurrentIndex(0);
    return projected && saved && stopped;
}
}

int runBatchTest(Window &window,const QString &output,bool recoveryTest) {
    if (!protocolTest() || !runRetainedTaskScopeTest() || !QDir().mkpath(output)) return 160;
    auto *tabs=window.findChild<QTabWidget*>("main_tabs");
    auto *projects=window.findChild<QTableView*>("projects_table");
    if (!tabs || !projects) return 161;
    tabs->setCurrentIndex(1);
    if (!await([&]{return window.loaded() && projects->model()->rowCount()==1;})) return 162;
    const auto index=projects->model()->index(0,1);
    projects->scrollTo(index);
    const auto point=projects->visualRect(index).center();
    QTest::mouseClick(projects->viewport(),Qt::LeftButton,Qt::NoModifier,point);
    QTest::mouseDClick(projects->viewport(),Qt::LeftButton,Qt::NoModifier,point);
    ProjectCard *card=nullptr;
    if (!await([&]{
        card=static_cast<ProjectCard*>(window.findChild<QDialog*>("project_card"));
        return card && card->loaded() && card->sourceLoaded();
    })) return 163;
    auto *workspace=card->findChild<QTabWidget*>("workspace_tabs");
    auto *toc=card->findChild<QTableWidget*>("card_source_toc");
    auto *button=card->findChild<QPushButton*>("card_translate_source");
    if (!workspace || !toc || !button || toc->rowCount()!=3) return 164;
    workspace->setCurrentIndex(1);
    if (recoveryTest) return runBatchRecoveryExercise(window,card,toc,output);
    if (window.liveBatchPilot()) return runLiveBatchExercise(window,card,toc,output);
    select(toc,0);
    if (button->isEnabled()) return 165;
    select(toc,2);
    if (button->isEnabled()) return 166;
    select(toc,1);
    if (!quotaExercise(card)) return 172;
    if (!exercise(window,card,output,true)) return 167;
    if (toc->item(0,5)->text().toLongLong()<=0 || toc->item(1,5)->text().toLongLong()!=0) return 168;
    select(toc,1);
    if (!exercise(window,card,output,false)) return 169;
    if (toc->item(1,5)->text().toLongLong()<=0) return 170;
    card->reject();
    QFile result(QDir(output).filePath("result.txt"));
    if (!result.open(QIODevice::WriteOnly)) return 171;
    result.write("PASS real Qt recorded batch, cancellation after first save, manifest-bound resume\n");
    return 0;
}
