//! Actual Qt manager on a seeded, already migrated disposable ledger.
#include "workspace_registry_test.h"
#include "window.h"
#include <QApplication>
#include <QComboBox>
#include <QElapsedTimer>
#include <QMessageBox>
#include <QTableWidget>
#include <QTest>
#include <cstdio>
#include <functional>

namespace {
bool until(const std::function<bool()> &predicate) {
    QElapsedTimer time;
    time.start();
    while (!predicate() && time.elapsed()<20000) QTest::qWait(25);
    return predicate();
}
}

int runWorkspaceErolateTest(Window &window) {
    auto *tabs=window.findChild<QTabWidget*>("main_tabs");
    auto *owners=window.findChild<QTableView*>("accounts_table");
    auto *button=window.findChild<QPushButton*>("erolate_button");
    if (!tabs || !owners || !button) return 210;
    tabs->setCurrentIndex(1);
    if (!until([&]{return window.loaded() && window.fixtureWritable();})) return 211;
    int row=-1;
    for (int i=0;i<owners->model()->rowCount();++i)
        if (owners->model()->index(i,1).data().toString()=="reference-new") row=i;
    if (row<0) return 212;
    owners->selectionModel()->select(owners->model()->index(row,0),
        QItemSelectionModel::ClearAndSelect|QItemSelectionModel::Rows);
    if (!until([&]{return window.loaded() && button->isEnabled();})) return 213;
    bool passed=false;
    QElapsedTimer dialogClock;
    dialogClock.start();
    QTimer inspect;
    inspect.setInterval(50);
    QObject::connect(&inspect,&QTimer::timeout,&window,[&]{
        auto *dialog=window.findChild<QDialog*>("erolate_workspace");
        if (!dialog) return;
        auto *links=dialog->findChild<QComboBox*>("erolate_links");
        auto *books=dialog->findChild<QTableWidget*>("erolate_books");
        auto *exclude=dialog->findChild<QPushButton*>("erolate_exclusion");
        auto *receipts=dialog->findChild<QLabel*>("erolate_receipts");
        if (!links || !books || !exclude || !receipts || links->count()!=2 || books->rowCount()==0) {
            if (dialogClock.elapsed()>25000) { inspect.stop(); dialog->reject(); }
            return;
        }
        // Never block a timer callback while a synchronous local read pumps events.
        inspect.stop();
        const auto targetRow=[&]{
            for (int i=0;i<books->rowCount();++i)
                if (books->item(i,0)->text()=="4000") return i;
            return -1;
        };
        if (targetRow()<0 || !receipts->text().contains("review: 1")) {dialog->reject();return;}
        const auto toggle=[&](const QString &expected){
            books->selectRow(targetRow());
            if (!exclude->isEnabled()) return false;
            QTimer::singleShot(100,dialog,[]{
                if (auto *box=qobject_cast<QMessageBox*>(QApplication::activeModalWidget()))
                    QTest::mouseClick(box->button(QMessageBox::Yes),Qt::LeftButton);
            });
            QTest::mouseClick(exclude,Qt::LeftButton);
            return until([&]{return targetRow()>=0 && books->item(targetRow(),2)->text()==expected;});
        };
        passed=toggle("Исключена") && toggle("Активна") && receipts->text().contains("review: 1");
        dialog->reject();
    });
    inspect.start();
    QTest::mouseClick(button,Qt::LeftButton);
    inspect.stop();
    if (!passed) return 214;
    std::puts("PASS Erolate Qt manager: scoped catalog, actual exclusion and readback, preserved receipt count");
    return 0;
}
