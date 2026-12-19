//! Native recorded publication test. No real site requests or credentials.
#include "window.h"
#include "project_card.h"
#include <QApplication>
#include <QAbstractItemView>
#include <QCheckBox>
#include <QComboBox>
#include <QDoubleSpinBox>
#include <QTableWidget>
#include <QDir>
#include <QElapsedTimer>
#include <QFile>
#include <QJsonArray>
#include <QJsonDocument>
#include <QListWidget>
#include <QMessageBox>
#include <QPlainTextEdit>
#include <QTest>
#include <QTimer>

namespace {
bool waitCard(ProjectCard *card) {
    QElapsedTimer clock;
    clock.start();
    while ((!card->loaded() || !card->sourceLoaded()) && clock.elapsed()<20000) QTest::qWait(25);
    return card->loaded() && card->sourceLoaded();
}

void selectRulate(QTableWidget *toc) {
    toc->clearSelection();
    toc->selectRow(0);
    toc->selectionModel()->select(toc->model()->index(2,0),QItemSelectionModel::Select|QItemSelectionModel::Rows);
}

bool consent(QDialog *dialog,QPushButton *approve) {
    bool no=false,yes=false;
    QTimer::singleShot(0,dialog,[&]{
        auto *box=qobject_cast<QMessageBox*>(QApplication::activeModalWidget());
        if (!box || box->objectName()!="pub_lab_consent") return;
        no=box->defaultButton()==box->button(QMessageBox::No);
        box->button(QMessageBox::No)->click();
    });
    approve->click();
    if (!no || !approve->isEnabled()) return false;
    QTimer::singleShot(0,dialog,[&]{
        auto *box=qobject_cast<QMessageBox*>(QApplication::activeModalWidget());
        if (!box || box->objectName()!="pub_lab_consent") return;
        yes=true;
        box->button(QMessageBox::Yes)->click();
    });
    approve->click();
    return yes;
}

bool review(QDialog *dialog,bool boosty) {
    auto *site=dialog->findChild<QComboBox*>("pub_lab_site");
    auto *posts=dialog->findChild<QListWidget*>("pub_lab_posts");
    auto *gaps=dialog->findChild<QCheckBox*>("pub_lab_gaps");
    auto *check=dialog->findChild<QPushButton*>("pub_lab_check");
    auto *approve=dialog->findChild<QPushButton*>("pub_lab_approve");
    auto *summary=dialog->findChild<QPlainTextEdit*>("pub_lab_summary");
    if (!site || !posts || !gaps || !check || !approve || !summary || approve->isEnabled()) return false;
    if (boosty) {
        site->setCurrentIndex(site->findData(QString("boosty")));
        if (posts->count()!=2) return false;
        for (int i=0;i<posts->count();++i) posts->item(i)->setCheckState(Qt::Checked);
    } else {
        check->click();
        if (approve->isEnabled() || !summary->toPlainText().contains("gaps")) return false;
        gaps->setChecked(true);
        if (!summary->toPlainText().isEmpty()) return false;
        auto *options=dialog->findChild<QTableWidget*>("pub_lab_chapter_options");
        auto *schedule=dialog->findChild<QComboBox*>("pub_lab_schedule");
        auto *spread=dialog->findChild<QDoubleSpinBox*>("pub_lab_spread");
        if (!options || options->rowCount()!=2 || !schedule || !spread) return false;
        options->item(1,1)->setCheckState(Qt::Unchecked);
        options->item(1,2)->setCheckState(Qt::Checked);
        schedule->setCurrentIndex(schedule->findData(QString("spread")));
        spread->setValue(0.02);
        auto *adsFree=dialog->findChild<QCheckBox*>("pub_lab_ads_free");
        auto *adsPaid=dialog->findChild<QCheckBox*>("pub_lab_ads_paid");
        if (!adsFree || !adsPaid) return false;
        adsFree->setChecked(true);
        adsPaid->setChecked(false);
    }
    if (!check->isEnabled()) return false;
    check->click();
    if (!approve->isEnabled() || !summary->toPlainText().contains("fingerprint")) return false;
    if (boosty && !summary->toPlainText().contains("Fixture level")) return false;
    return consent(dialog,approve);
}

bool manualLifecycle(Window &window,ProjectCard *card,int index) {
    auto *life=card->findChild<QComboBox*>("card_lifecycle");
    if (!life || !life->isEnabled() || !window.fixtureWritable()) return false;
    life->showPopup();
    auto *view=life->view();
    const auto target=view->model()->index(index,0);
    QTest::mouseClick(view->viewport(),Qt::LeftButton,Qt::NoModifier,view->visualRect(target).center());
    QElapsedTimer clock;
    clock.start();
    while ((!card->loaded() || !card->sourceLoaded() || !window.loaded()
            || !life->isEnabled() || life->currentIndex()!=index) && clock.elapsed()<20000) QTest::qWait(25);
    return card->loaded() && card->sourceLoaded() && window.loaded()
        && life->isEnabled() && life->currentIndex()==index && window.fixtureWritable();
}

bool exercise(Window &window,ProjectCard *card,QPushButton *button,const QString &output,bool boosty,bool cancel) {
    if (!button->isEnabled()) return false;
    bool opened=false,approved=false,admitted=false,done=false;
    QTimer monitor;
    monitor.setInterval(25);
    QObject::connect(&monitor,&QTimer::timeout,&monitor,[&]{
        auto *dialog=qobject_cast<QDialog*>(QApplication::activeModalWidget());
        if (!dialog || dialog->objectName()!="publication_lab") return;
        auto *begin=dialog->findChild<QPushButton*>("pub_lab_begin");
        auto *stop=dialog->findChild<QPushButton*>("pub_lab_stop");
        auto *close=dialog->findChild<QPushButton*>("pub_lab_close");
        auto *status=dialog->findChild<QLabel*>("pub_lab_status");
        if (!begin || !stop || !close || !status) { dialog->reject(); return; }
        if (!opened) {
            opened=true;
            approved=review(dialog,boosty);
            if (!approved) dialog->reject();
            return;
        }
        if (!admitted && begin->isEnabled()) {
            admitted=!window.collectionIdle() && !close->isEnabled() && !window.fixtureWritable();
            if (cancel) stop->click();
            else begin->click();
        }
        if (approved && close->isEnabled()) {
            done=admitted && status->property("confirmed").toBool()
                && status->property("saved").toLongLong()==(cancel?0:2);
            if (done && !boosty && !cancel) {
                auto *summary=dialog->findChild<QPlainTextEdit*>("pub_lab_summary");
                if (!summary) done=false;
                else {
                    const auto result=QJsonDocument::fromJson(summary->toPlainText().toUtf8())
                        .object()["result"].toObject();
                    done=result["status"]=="FINISHED"
                        && result["fixture_progress"].toArray()==QJsonArray{1,2}
                        && result["fixture_toc_reads"].toInt(-1)==6
                        && result["fixture_elapsed"].toDouble()>=36.0
                        && result["post_sync"].toObject()["chapters"].toInt(-1)==2
                        && result["fixture_ads"].toObject().keys()==QStringList{"8000000003"}
                        && result["fixture_ads"].toObject()["8000000003"].toString().contains("FULL_CYCLE_PROJECT_ADS_V1");
                }
            }
            if (done) done=dialog->grab().save(QDir(output).filePath(
                cancel?"recorded-cancel.png":(boosty?"recorded-boosty.png":"recorded-rulate.png")));
            close->click();
        }
    });
    monitor.start();
    button->click();
    monitor.stop();
    return opened && approved && admitted && done && window.collectionIdle() && waitCard(card);
}
}

int runPublicationLabExercise(Window &window,ProjectCard *card,QTableWidget *toc,
                              QPushButton *button,const QString &output) {
    selectRulate(toc);
    if (!exercise(window,card,button,output,false,true)) return 200;
    selectRulate(toc);
    if (!exercise(window,card,button,output,false,false)) return 201;
    if (window.managedProfile() && (!manualLifecycle(window,card,1) || !manualLifecycle(window,card,0))) return 204;
    toc->clearSelection();
    if (!exercise(window,card,button,output,true,false)) return 202;
    card->reject();
    if (window.managedProfile()) {
        window.close();
        QElapsedTimer clock;
        clock.start();
        while (window.isVisible() && clock.elapsed()<20000) QTest::qWait(25);
        if (window.isVisible() || window.fixtureWritable() || window.collectionIdle()) return 205;
    }
    QFile result(QDir(output).filePath("result.txt"));
    if (!result.open(QIODevice::WriteOnly)) return 203;
    result.write("PASS native recorded Rulate and Boosty publication, cancellation and scoped settlement\n");
    result.write("PASS shared Rulate queue: mixed access, spread pacing, two durable receipts and six TOC observations\n");
    result.write("PASS advertising on free chapter only, separate verified fragment\n");
    if (window.managedProfile()) result.write("PASS managed owner, manual lifecycle between jobs, drained close\n");
    return 0;
}
