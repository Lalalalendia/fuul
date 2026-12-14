//! Ordinary workspace path. Real export, never fake remote receipt.
#include "project_card.h"
#include <QApplication>
#include <QDir>
#include <QFileInfo>
#include <QLineEdit>
#include <QListWidget>
#include <QPlainTextEdit>
#include <QPushButton>
#include <QTest>
#include <QTimer>

namespace {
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
        passed=exportReviewed(*dialog,folder.filePath("rulate-package.zip"),false)
            && exportReviewed(*dialog,folder.filePath("boosty-package.zip"),true);
        dialog->reject();
    });
    monitor.start();
    button->click();
    monitor.stop();
    return passed?0:184;
}
