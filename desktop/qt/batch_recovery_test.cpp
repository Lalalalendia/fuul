//! Exercise real native local recovery on staged recorded evidence, without Gemini.
#include "window.h"
#include "project_card.h"
#include "batch_dialog.h"
#include "batch_protocol.h"
#include <QApplication>
#include <QComboBox>
#include <QDir>
#include <QElapsedTimer>
#include <QFile>
#include <QMessageBox>
#include <QPlainTextEdit>
#include <QTest>
#include <QTimer>

namespace {
QJsonObject step(const QString &name,int done) {
    return {{"event",name},{"done",done},{"total",2}};
}

QJsonObject saved(int id) {
    return {{"status","DATABASE_SAVED"},{"chapter_index",id},{"revision_id",id+100},
        {"source_hash",QString(64,QChar('a'))},{"production_authority",false}};
}

QJsonObject terminal(const QString &status,const QJsonArray &receipts) {
    auto row=step("finished",static_cast<int>(receipts.size()));
    row["job_kind"]="translation_batch";
    row["provider_mode"]="live_recovery";
    row["provider_starts"]=0;
    row["worker_closed"]=true;
    row["production_authority"]=false;
    row["status"]=status;
    row["saved"]=receipts;
    return row;
}

bool protocolTest() {
    const QJsonArray chapters{QJsonObject{{"chapter_index",1},{"source_hash",QString(64,QChar('a'))}},
        QJsonObject{{"chapter_index",2},{"source_hash",QString(64,QChar('a'))}}};
    BatchProtocol forbidden(chapters,1,true,{},true);
    if (forbidden.accept(step("translate",0),false)!=BatchProtocol::Fault) return false;
    BatchProtocol held(chapters,1,true,{},true);
    if (held.accept(terminal("BATCH_HELD",QJsonArray{saved(1)}),false)!=BatchProtocol::NoReply
        || !held.confirmed() || held.saved()!=1 || held.terminalStatus()!="BATCH_HELD") return false;
    BatchProtocol wrong(chapters,1,true,{},true);
    auto bad=terminal("BATCH_RECOVERY_PENDING",QJsonArray{saved(1)});
    bad["provider_starts"]=1;
    if (wrong.accept(bad,false)!=BatchProtocol::Fault) return false;
    BatchProtocol foreign(chapters,1,true,{},true);
    auto receipt=saved(1);
    receipt["source_hash"]=QString(64,QChar('b'));
    if (foreign.accept(terminal("BATCH_RECOVERY_PENDING",QJsonArray{receipt}),false)!=BatchProtocol::Fault)
        return false;
    BatchProtocol early(chapters,1,true,{},true);
    if (early.accept(terminal("BATCH_COMPLETED",QJsonArray{saved(1)}),false)!=BatchProtocol::Fault)
        return false;
    BatchProtocol recovered(chapters,1,true,{},true);
    auto event=step("chapter_saved",2);
    event["chapter_index"]=2;
    event["revision_id"]=102;
    return recovered.accept(step("commit",1),false)==BatchProtocol::Continue
        && recovered.accept(event,false)==BatchProtocol::NoReply
        && recovered.accept(terminal("BATCH_COMPLETED",QJsonArray{saved(1),saved(2)}),false)==BatchProtocol::NoReply
        && recovered.confirmed() && recovered.saved()==2;
}

void choose(ProjectCard *card,const QString &name) {
    QTimer::singleShot(0,card,[name]{
        auto *menu=qobject_cast<QMessageBox*>(QApplication::activeModalWidget());
        if (!menu || menu->objectName()!="batch_recovery_menu") return;
        auto *action=menu->findChild<QPushButton*>(name);
        if (action) action->click();
        else menu->reject();
    });
}

bool cancelRepair(Window &window,ProjectCard *card,QPushButton *button,const QString &output) {
    bool approved=false,waiting=false,cancelled=false,opened=false;
    QTimer monitor;
    monitor.setInterval(25);
    QObject::connect(&monitor,&QTimer::timeout,&monitor,[&]{
        auto *job=dynamic_cast<BatchDialog*>(QApplication::activeModalWidget());
        if (job) {
            auto *begin=job->findChild<QPushButton*>("batch_begin_send");
            auto *stop=job->findChild<QPushButton*>("batch_stop");
            auto *close=job->findChild<QPushButton*>("batch_close");
            auto *progress=job->findChild<QProgressBar*>("batch_progress");
            if (!begin || !stop || !close || !progress) return;
            if (!waiting && begin->isEnabled()) {
                waiting=progress->value()==1 && !window.collectionIdle();
                stop->click();
            }
            if (close->isEnabled()) {
                cancelled=waiting && job->confirmed() && job->cancelled()
                    && job->terminalStatus()=="BATCH_CANCELLED" && progress->value()==1;
                if (cancelled) cancelled=job->grab().save(QDir(output).filePath("repair-cancelled.png"));
                close->click();
            }
            return;
        }
        auto *dialog=qobject_cast<QDialog*>(QApplication::activeModalWidget());
        if (!dialog || dialog->objectName()!="batch_repair_review" || opened) return;
        opened=true;
        auto *approve=dialog->findChild<QPushButton*>("batch_repair_approve");
        auto *key=dialog->findChild<QComboBox*>("batch_repair_key");
        if (!approve || !approve->isEnabled() || !key || key->count()<1) { dialog->reject(); return; }
        bool defaultNo=false;
        QTimer::singleShot(0,dialog,[&]{
            auto *consent=qobject_cast<QMessageBox*>(QApplication::activeModalWidget());
            if (!consent || consent->objectName()!="batch_repair_consent") return;
            defaultNo=consent->defaultButton()==consent->button(QMessageBox::No);
            consent->button(QMessageBox::No)->click();
        });
        approve->click();
        if (!defaultNo || !dialog->isVisible()) { dialog->reject(); return; }
        QTimer::singleShot(0,dialog,[&]{
            auto *consent=qobject_cast<QMessageBox*>(QApplication::activeModalWidget());
            if (!consent || consent->objectName()!="batch_repair_consent") return;
            approved=true;
            consent->button(QMessageBox::Yes)->click();
        });
        approve->click();
        if (!approved) dialog->reject();
    });
    choose(card,"batch_recover_inspect");
    monitor.start();
    button->click();
    monitor.stop();
    QElapsedTimer clock;
    clock.start();
    while ((!card->loaded() || !card->sourceLoaded()) && clock.elapsed()<20000) QTest::qWait(25);
    return approved && waiting && cancelled && window.collectionIdle() && card->loaded() && card->sourceLoaded();
}

bool inspect(ProjectCard *card,QPushButton *button,const QString &output) {
    bool verified=false;
    QTimer monitor;
    monitor.setInterval(25);
    QObject::connect(&monitor,&QTimer::timeout,&monitor,[&]{
        auto *dialog=qobject_cast<QDialog*>(QApplication::activeModalWidget());
        if (!dialog || dialog->objectName()!="batch_repair_review") return;
        auto *text=dialog->findChild<QPlainTextEdit*>("batch_repair_plan");
        verified=text && text->property("strict_status").toString()=="REVIEW_READY"
            && !dialog->findChild<QPushButton*>("batch_repair_approve")
            && dialog->grab().save(QDir(output).filePath("missing-review.png"));
        dialog->accept();
    });
    choose(card,"batch_recover_inspect");
    monitor.start();
    button->click();
    monitor.stop();
    return verified;
}

bool recover(Window &window,ProjectCard *card,QPushButton *button,const QString &output,bool repair) {
    bool verified=false;
    QTimer monitor;
    monitor.setInterval(25);
    QObject::connect(&monitor,&QTimer::timeout,&monitor,[&]{
        auto *job=dynamic_cast<BatchDialog*>(QApplication::activeModalWidget());
        if (!job) return;
        auto *close=job->findChild<QPushButton*>("batch_close");
        auto *progress=job->findChild<QProgressBar*>("batch_progress");
        if (!close || !progress || !close->isEnabled()) return;
        verified=!job->findChild<QPushButton*>("batch_begin_send") && job->confirmed()
            && !job->cancelled() && progress->value()==(repair?2:1)
            && job->terminalStatus()==(repair?"BATCH_COMPLETED":"BATCH_RECOVERY_PENDING");
        if (verified) verified=job->grab().save(QDir(output).filePath("local-recovery.png"));
        close->click();
    });
    choose(card,repair?"batch_recover_import":"batch_recover_completed");
    monitor.start();
    button->click();
    monitor.stop();
    QElapsedTimer clock;
    clock.start();
    while ((!card->loaded() || !card->sourceLoaded()) && clock.elapsed()<20000) QTest::qWait(25);
    return verified && window.collectionIdle() && card->loaded() && card->sourceLoaded();
}
}

int runBatchRecoveryExercise(Window &window,ProjectCard *card,QTableWidget *toc,const QString &output) {
    if (!window.liveBatchPilot() || !protocolTest()) return 190;
    auto *button=card->findChild<QPushButton*>("card_batch_recovery");
    toc->clearSelection();
    if (!button || !button->isEnabled() || toc->rowCount()!=3) return 191;
    const bool repair=toc->item(0,5)->text().toLongLong()>0;
    if (toc->item(1,5)->text().toLongLong()!=0) return 192;
    if (qEnvironmentVariableIsSet("FUUL_TEST_REPAIR_CANCEL")) {
        if (!repair || !cancelRepair(window,card,button,output)
            || toc->item(1,5)->text().toLongLong()!=0) return 197;
        card->reject();
        QFile result(QDir(output).filePath("result.txt"));
        if (!result.open(QIODevice::WriteOnly)) return 198;
        result.write("PASS native repair approval and cancellation before send\n");
        return 0;
    }
    if (repair && !inspect(card,button,output)) return 193;
    if (!recover(window,card,button,output,repair)) return 194;
    if (toc->item(0,5)->text().toLongLong()<=0
        || (toc->item(1,5)->text().toLongLong()>0)!=repair) return 195;
    card->reject();
    QFile result(QDir(output).filePath("result.txt"));
    if (!result.open(QIODevice::WriteOnly)) return 196;
    result.write("PASS native local recovery: verified prefix and credential-free import\n");
    return 0;
}
