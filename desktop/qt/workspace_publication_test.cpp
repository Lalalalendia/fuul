//! Ordinary workspace path. Real export, never fake remote receipt.
#include "project_card.h"
#include <QApplication>
#include <QDir>
#include <QDateTimeEdit>
#include <QSpinBox>
#include <QFileInfo>
#include <QLineEdit>
#include <QListWidget>
#include <QPlainTextEdit>
#include <QPushButton>
#include <QTest>
#include <QTimer>

namespace {
bool createBoostyParts(QDialog &dialog,bool savePlan) {
    auto *open=dialog.findChild<QPushButton*>("boosty_plan_open");
    if (!open || !open->isEnabled()) return false;
    bool passed=false;
    QTimer monitor;
    monitor.setInterval(25);
    QObject::connect(&monitor,&QTimer::timeout,&monitor,[&]{
        auto *plan=qobject_cast<QDialog*>(QApplication::activeModalWidget());
        if (!plan || plan->objectName()!="boosty_plan_dialog") return;
        monitor.stop();
        auto *first=plan->findChild<QSpinBox*>("boosty_plan_first");
        auto *last=plan->findChild<QSpinBox*>("boosty_plan_last");
        auto *part=plan->findChild<QSpinBox*>("boosty_plan_part");
        auto *count=plan->findChild<QSpinBox*>("boosty_plan_count");
        auto *date=plan->findChild<QDateTimeEdit*>("boosty_plan_date");
        auto *level=plan->findChild<QComboBox*>("boosty_plan_level");
        auto *check=plan->findChild<QPushButton*>("boosty_plan_check");
        auto *save=plan->findChild<QPushButton*>("boosty_plan_save");
        auto *summary=plan->findChild<QPlainTextEdit*>("boosty_plan_summary");
        if (!first||!last||!part||!count||!date||!level||!check||!save||!summary
            || level->count()!=1 || first->value()!=1 || last->value()!=2) {
            plan->reject(); return;
        }
        part->setValue(1);
        count->setValue(1);
        date->setDateTime(QDateTime(QDate(2099,1,2),QTime(12,0)));
        check->click();
        if (!save->isEnabled() || !summary->toPlainText().contains("Часть 2")) {
            plan->reject(); return;
        }
        last->setValue(1);
        if (save->isEnabled()) { plan->reject(); return; }
        last->setValue(2);
        check->click();
        if (!save->isEnabled()) { plan->reject(); return; }
        passed=true;
        if (savePlan) {
            save->click();
            if (plan->isVisible()) { passed=false; plan->reject(); }
        } else plan->reject();
    });
    monitor.start();
    open->click();
    monitor.stop();
    auto *posts=dialog.findChild<QListWidget*>("pub_lab_posts");
    return passed && posts && posts->count()==(savePlan?2:0);
}

bool exportReviewed(QDialog &dialog,const QString &path,bool boosty) {
    auto *site=dialog.findChild<QComboBox*>("pub_lab_site");
    auto *posts=dialog.findChild<QListWidget*>("pub_lab_posts");
    auto *check=dialog.findChild<QPushButton*>("pub_lab_check");
    auto *approve=dialog.findChild<QPushButton*>("pub_lab_approve");
    auto *summary=dialog.findChild<QPlainTextEdit*>("pub_lab_summary");
    auto *destination=dialog.findChild<QLineEdit*>("publication_export_path");
    auto *status=dialog.findChild<QLabel*>("pub_lab_status");
    auto *send=dialog.findChild<QPushButton*>("pub_lab_begin");
    if (!site || !posts || !check || !approve || !summary || !destination || !status || !send
        || send->isVisible() || send->isEnabled()) return false;
    site->setCurrentIndex(site->findData(QString(boosty?"boosty":"rulate")));
    if (boosty) {
        if (posts->count()!=2) return false;
        for (int i=0;i<posts->count();++i) posts->item(i)->setCheckState(Qt::Checked);
    }
    if (!check->isEnabled()) return false;
    check->click();
    if (!approve->isEnabled() || !summary->toPlainText().contains("fingerprint")) return false;
    destination->setText(path);
    approve->click();
    if (!status->property("exported").toBool() || !QFileInfo(path).isFile()) return false;
    approve->click();
    return !status->property("exported").toBool() && !approve->isEnabled() && QFileInfo(path).isFile();
}
}

int exerciseWorkspacePublication(ProjectCard &card,const QString &root) {
    auto *tabs=card.findChild<QTabWidget*>("workspace_tabs");
    auto *toc=card.findChild<QTableWidget*>("card_source_toc");
    auto *button=card.findChild<QPushButton*>("card_publication_preview");
    if (!tabs || !toc || toc->rowCount()!=2 || !button) return 182;
    tabs->setCurrentIndex(1);
    toc->selectAll();
    if (!button->isEnabled()) return 183;
    bool passed=false;
    QTimer monitor;
    monitor.setInterval(50);
    QObject::connect(&monitor,&QTimer::timeout,&card,[&]{
        auto *dialog=qobject_cast<QDialog*>(QApplication::activeModalWidget());
        if (!dialog || dialog->objectName()!="publication_workspace") return;
        monitor.stop();
        const QDir folder(root);
        passed=createBoostyParts(*dialog,false)
            && createBoostyParts(*dialog,true)
            && exportReviewed(*dialog,folder.filePath("rulate-package.zip"),false)
            && exportReviewed(*dialog,folder.filePath("boosty-package.zip"),true);
        dialog->reject();
    });
    monitor.start();
    button->click();
    monitor.stop();
    return passed?0:184;
}
