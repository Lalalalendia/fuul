#include "workspace_keys_dialog.h"
#include "window.h"
#include <QApplication>
#include <QCryptographicHash>
#include <QElapsedTimer>
#include <QLineEdit>
#include <QMessageBox>
#include <QTableWidget>
#include <QTest>

namespace {
bool addKey(QDialog &dialog,const QString &value,int expected) {
    auto *input=dialog.findChild<QLineEdit*>("workspace_key_secret");
    auto *button=dialog.findChild<QPushButton*>("workspace_key_add");
    auto *table=dialog.findChild<QTableWidget*>("workspace_keys_table");
    if (!input || input->echoMode()!=QLineEdit::Password || !button || !button->isEnabled() || !table)
        return false;
    input->setText(value);
    button->click();
    return input->text().isEmpty() && table->rowCount()==expected;
}

bool selectKey(QTableWidget &table,const QString &secret) {
    const auto id=QString::fromLatin1(QCryptographicHash::hash(secret.toUtf8(),QCryptographicHash::Sha256).toHex());
    for (int row=0;row<table.rowCount();++row) {
        if (table.item(row,0)->data(Qt::UserRole).toString()==id) {
            table.selectRow(row);
            return true;
        }
    }
    return false;
}

bool exercise(QDialog &dialog,bool reopen) {
    auto *table=dialog.findChild<QTableWidget*>("workspace_keys_table");
    auto *init=dialog.findChild<QCheckBox*>("workspace_key_initialize");
    auto *status=dialog.findChild<QLabel*>("workspace_keys_status");
    auto *remove=dialog.findChild<QPushButton*>("workspace_key_remove");
    if (!table || !init || !status || !remove) return false;
    const auto first=QString("AIza")+QString(35,QChar('d'));
    const auto second=QString("AIza")+QString(35,QChar('e'));
    if (!reopen) {
        if (table->rowCount()!=0 || !init->isEnabled() || init->isChecked()) return false;
        if (!addKey(dialog,first,0) || !status->text().startsWith("Не сохранено")) return false;
        init->setChecked(true);
        if (!addKey(dialog,first,1) || init->isEnabled()
            || table->item(0,1)->text()!="Не проверен") return false;
        if (!addKey(dialog,first,1) || !status->text().startsWith("Не сохранено")) return false;
        return addKey(dialog,second,2) && selectKey(*table,first);
    }
    if (table->rowCount()!=2 || init->isEnabled() || !selectKey(*table,first) || !remove->isEnabled())
        return false;
    bool defaultNo=false;
    QTimer::singleShot(0,&dialog,[&] {
        auto *box=qobject_cast<QMessageBox*>(QApplication::activeModalWidget());
        if (!box) return;
        defaultNo=box->defaultButton()==box->button(QMessageBox::No);
        box->button(QMessageBox::No)->click();
    });
    remove->click();
    if (!defaultNo || table->rowCount()!=2) return false;
    QTimer::singleShot(0,&dialog,[] {
        auto *box=qobject_cast<QMessageBox*>(QApplication::activeModalWidget());
        if (box) box->button(QMessageBox::Yes)->click();
    });
    remove->click();
    return table->rowCount()==1 && selectKey(*table,second);
}
}

int runWorkspaceKeysTest(Window &window,bool reopen) {
    auto *tabs=window.findChild<QTabWidget*>("main_tabs");
    auto *settings=window.findChild<QPushButton*>("settings_button");
    if (!tabs || !settings) return 141;
    tabs->setCurrentIndex(1);
    QElapsedTimer clock;
    clock.start();
    while ((!window.loaded() || !settings->isEnabled()) && clock.elapsed()<20000) QTest::qWait(25);
    if (!window.loaded() || !settings->isEnabled()) return 142;
    bool passed=false;
    QTimer monitor;
    monitor.setInterval(50);
    QObject::connect(&monitor,&QTimer::timeout,&window,[&] {
        auto *dialog=qobject_cast<QDialog*>(QApplication::activeModalWidget());
        if (!dialog || dialog->objectName()!="workspace_keys_dialog") return;
        monitor.stop();
        passed=exercise(*dialog,reopen);
        dialog->reject();
    });
    monitor.start();
    settings->click();
    monitor.stop();
    return passed?0:143;
}
