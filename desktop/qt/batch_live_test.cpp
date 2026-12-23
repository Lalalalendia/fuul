//! Native approval boundary acceptance. Never click the first-send permission.
#include "window.h"
#include "project_card.h"
#include "batch_dialog.h"
#include "batch_protocol.h"
#include <QApplication>
#include <QComboBox>
#include <QDir>
#include <QElapsedTimer>
#include <QFile>
#include <QListWidget>
#include <QMessageBox>
#include <QPlainTextEdit>
#include <QSpinBox>
#include <QTest>
#include <QTimer>

namespace {
QJsonObject event(const QString &name,int done) {
    return {{"event",name},{"done",done},{"total",2}};
}

QJsonObject saved(int id) {
    return {{"status","DATABASE_SAVED"},{"chapter_index",id},{"revision_id",id+100},
        {"source_hash",QString(64,QChar('a'))},{"production_authority",false}};
}

bool liveProtocol() {
    const QJsonArray chapters{QJsonObject{{"chapter_index",1},{"source_hash",QString(64,QChar('a'))}},
        QJsonObject{{"chapter_index",2},{"source_hash",QString(64,QChar('a'))}}};
    const QJsonArray waves{
        QJsonObject{{"assignments",QJsonArray{QJsonObject{{"chapter_index",1}}}}},
        QJsonObject{{"assignments",QJsonArray{QJsonObject{{"chapter_index",2}}}}}};
    BatchProtocol protocol(chapters,2,false,waves),wrong(chapters,2,false,waves);
    if (wrong.accept(event("translate",0),false)!=BatchProtocol::Continue
        || wrong.accept(event("commit",0),false)!=BatchProtocol::Fault) return false;
    for (int i=0;i<2;++i) {
        auto joined=event("wave_joined",i);
        joined["workers_joined"]=1;
        joined["completed"]=1;
        joined["outcomes"]=QJsonArray{QJsonObject{{"state","COMPLETED"},{"http_status",200}}};
        joined["automatic_retry"]=false;
        auto receipt=event("chapter_saved",i+1);
        receipt["chapter_index"]=i+1;
        receipt["revision_id"]=i+101;
        if (protocol.accept(event("translate",i),false)!=BatchProtocol::Continue
            || protocol.accept(joined,false)!=BatchProtocol::NoReply
            || protocol.accept(event("commit",i),false)!=BatchProtocol::Continue
            || protocol.accept(receipt,false)!=BatchProtocol::NoReply) return false;
    }
    auto terminal=event("finished",2);
    terminal["job_kind"]="translation_batch";
    terminal["provider_mode"]="live";
    terminal["worker_closed"]=true;
    terminal["production_authority"]=false;
    terminal["automatic_retry"]=false;
    terminal["status"]="BATCH_COMPLETED";
    terminal["saved"]=QJsonArray{saved(1),saved(2)};
    if (protocol.accept(terminal,false)!=BatchProtocol::NoReply || !protocol.confirmed()) return false;
    BatchProtocol cancel(chapters,1,false,waves);
    if (cancel.accept(event("translate",0),true)!=BatchProtocol::Cancel) return false;
    terminal["done"]=0;
    terminal["status"]="BATCH_CANCELLED";
    terminal["saved"]=QJsonArray{};
    terminal["provider_mode"]="replay";
    if (cancel.accept(terminal,true)!=BatchProtocol::Fault) return false;
    BatchProtocol invalidHttp(chapters,2,false,waves);
    auto malformed=event("wave_joined",0);
    malformed["workers_joined"]=1;
    malformed["completed"]=1;
    malformed["automatic_retry"]=false;
    malformed["outcomes"]=QJsonArray{QJsonObject{{"state","COMPLETED"},{"http_status",999}}};
    if (invalidHttp.accept(event("translate",0),false)!=BatchProtocol::Continue
        || invalidHttp.accept(malformed,false)!=BatchProtocol::Fault) return false;
    BatchProtocol invalidWidth(chapters,2,false,waves);
    auto joined=event("wave_joined",0);
    joined["workers_joined"]=2; joined["completed"]=2;
    return invalidWidth.accept(event("translate",0),false)==BatchProtocol::Continue
        && invalidWidth.accept(joined,false)==BatchProtocol::Fault;
}

void select(QTableWidget *toc,int last) {
    toc->clearSelection();
    toc->setRangeSelected(QTableWidgetSelectionRange(0,0,last,toc->columnCount()-1),true);
}

bool fillDraft(QDialog &dialog) {
    auto *models=dialog.findChild<QComboBox*>("batch_review_model");
    auto *keys=dialog.findChild<QListWidget*>("batch_review_keys");
    auto *workers=dialog.findChild<QSpinBox*>("batch_review_workers");
    auto *prompt=dialog.findChild<QPlainTextEdit*>("batch_review_prompt");
    auto *draft=dialog.findChild<QPushButton*>("batch_review_draft");
    auto *approve=dialog.findChild<QPushButton*>("batch_review_approve");
    if (!models || !keys || !workers || !prompt || !draft || !approve || approve->isEnabled()) return false;
    const auto model=models->findData(QString("gemini-2.5-flash"));
    if (model<0) return false;
    models->setCurrentIndex(model);
    for (int i=0;i<keys->count();++i) {
        auto *item=keys->item(i);
        if (item->flags().testFlag(Qt::ItemIsEnabled)) item->setCheckState(Qt::Checked);
    }
    workers->setValue(2);
    prompt->setPlainText("Translate the selected chapters into Russian.");
    if (!draft->isEnabled()) return false;
    draft->click();
    if (!approve->isEnabled()) return false;
    prompt->appendPlainText("Preserve accepted terminology.");
    if (approve->isEnabled()) return false;
    draft->click();
    return approve->isEnabled();
}

bool approveDraft(QDialog &dialog) {
    auto *approve=dialog.findChild<QPushButton*>("batch_review_approve");
    if (!approve || !approve->isEnabled()) return false;
    bool defaultNo=false,yes=false;
    QTimer::singleShot(0,&dialog,[&]{
        auto *box=qobject_cast<QMessageBox*>(QApplication::activeModalWidget());
        if (!box || box->objectName()!="batch_live_consent") return;
        defaultNo=box->defaultButton()==box->button(QMessageBox::No);
        box->button(QMessageBox::No)->click();
    });
    approve->click();
    if (!defaultNo || !dialog.isVisible() || !approve->isEnabled()) return false;
    QTimer::singleShot(0,&dialog,[&]{
        auto *box=qobject_cast<QMessageBox*>(QApplication::activeModalWidget());
        if (!box || box->objectName()!="batch_live_consent") return;
        yes=true;
        box->button(QMessageBox::Yes)->click();
    });
    approve->click();
    return yes;
}
}

int runLiveBatchExercise(Window &window,ProjectCard *card,QTableWidget *toc,const QString &output) {
    if (!liveProtocol()) return 180;
    auto *button=card->findChild<QPushButton*>("card_translate_source");
    if (!button) return 181;
    select(toc,2);
    if (button->isEnabled()) return 182;
    select(toc,1);
    if (!button->isEnabled()) return 183;
    bool approved=false,waiting=false,cancelled=false;
    QTimer monitor;
    monitor.setInterval(25);
    QObject::connect(&monitor,&QTimer::timeout,&monitor,[&]{
        auto *job=dynamic_cast<BatchDialog*>(QApplication::activeModalWidget());
        if (!job) return;
        auto *begin=job->findChild<QPushButton*>("batch_begin_send");
        auto *stop=job->findChild<QPushButton*>("batch_stop");
        auto *close=job->findChild<QPushButton*>("batch_close");
        auto *progress=job->findChild<QProgressBar*>("batch_progress");
        if (!begin || !stop || !close || !progress) return;
        if (!waiting && begin->isEnabled()) {
            waiting=progress->value()==0 && !window.collectionIdle() && !close->isEnabled();
            stop->click();
        }
        if (close->isEnabled()) {
            cancelled=waiting && job->confirmed() && job->cancelled() && progress->value()==0;
            if (cancelled) cancelled=job->grab().save(QDir(output).filePath("cancel-before-send.png"));
            close->click();
        }
    });
    QTimer::singleShot(0,card,[&]{
        auto *dialog=qobject_cast<QDialog*>(QApplication::activeModalWidget());
        if (!dialog || dialog->objectName()!="batch_key_review") return;
        if (!fillDraft(*dialog)) { dialog->reject(); return; }
        approved=approveDraft(*dialog);
        if (!approved) dialog->reject();
    });
    monitor.start();
    button->click();
    monitor.stop();
    if (!approved || !waiting || !cancelled || !window.collectionIdle()) return 184;
    QElapsedTimer clock;
    clock.start();
    while ((!card->loaded() || !card->sourceLoaded()) && clock.elapsed()<20000) QTest::qWait(25);
    if (!card->loaded() || !card->sourceLoaded()) return 185;
    select(toc,1);
    if (!button->isEnabled()) return 186;
    bool retained=false;
    QTimer::singleShot(0,card,[&]{
        auto *dialog=qobject_cast<QDialog*>(QApplication::activeModalWidget());
        if (!dialog || dialog->objectName()!="batch_key_review") return;
        auto *approve=dialog->findChild<QPushButton*>("batch_review_approve");
        retained=approve && !approve->isVisible() && !approve->isEnabled();
        dialog->reject();
    });
    button->click();
    if (!retained) return 187;
    card->reject();
    QFile result(QDir(output).filePath("result.txt"));
    if (!result.open(QIODevice::WriteOnly)) return 188;
    result.write("PASS native live batch approval and cancellation before send\n");
    return 0;
}
