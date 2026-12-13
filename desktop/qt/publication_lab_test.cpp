//! Native recorded publication test. No real site requests or credentials.
#include "window.h"
#include "project_card.h"
#include <QApplication>
#include <QCheckBox>
#include <QComboBox>
#include <QDir>
#include <QElapsedTimer>
#include <QFile>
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
    }
    if (!check->isEnabled()) return false;
    check->click();
    if (!approve->isEnabled() || !summary->toPlainText().contains("fingerprint")) return false;
    if (boosty && !summary->toPlainText().contains("Fixture level")) return false;
    return consent(dialog,approve);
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
            admitted=!window.collectionIdle() && !close->isEnabled();
            if (cancel) stop->click();
            else begin->click();
        }
        if (approved && close->isEnabled()) {
            done=admitted && status->property("confirmed").toBool()
                && status->property("saved").toLongLong()==(cancel?0:2);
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
    toc->clearSelection();
    if (!exercise(window,card,button,output,true,false)) return 202;
    card->reject();
    QFile result(QDir(output).filePath("result.txt"));
    if (!result.open(QIODevice::WriteOnly)) return 203;
    result.write("PASS native recorded Rulate and Boosty publication, cancellation and scoped settlement\n");
    return 0;
}
