#include "workspace_registry_test.h"
#include "window.h"
#include <QDialogButtonBox>
#include <QElapsedTimer>
#include <QLineEdit>
#include <QSpinBox>
#include <QTest>
#include <functional>

namespace {
bool waitFor(const std::function<bool()> &condition) {
    QElapsedTimer clock;
    clock.start();
    while (!condition() && clock.elapsed() < 15000) QTest::qWait(25);
    return condition();
}

int rowFor(QTableView *view, int column, const QString &text) {
    for (int row=0; row<view->model()->rowCount(); ++row)
        if (view->model()->index(row,column).data().toString()==text) return row;
    return -1;
}

bool fill(Window &window, const QString &button, const QString &dialogName,
          const QString &url, const QString &text, bool account, bool cancel=false) {
    auto *launch=window.findChild<QPushButton*>(button);
    if (!launch || !launch->isEnabled()) return false;
    bool entered=false;
    // The timer runs in the real modal dialog's event loop.
    QTimer::singleShot(100,&window,[&]{
        auto *dialog=window.findChild<QDialog*>(dialogName);
        if (!dialog) return;
        auto *address=dialog->findChild<QLineEdit*>("registry_url");
        auto *name=dialog->findChild<QLineEdit*>(account?"registry_login":"registry_title");
        auto *box=dialog->findChild<QDialogButtonBox*>("registry_buttons");
        if (!address || !name || !box) { dialog->reject(); return; }
        address->setText(url);
        name->setText(text);
        if (!account) {
            auto *count=dialog->findChild<QSpinBox*>("registry_count");
            if (!count) { dialog->reject(); return; }
            count->setValue(12);
        }
        entered=true;
        QTest::mouseClick(box->button(cancel?QDialogButtonBox::Cancel:QDialogButtonBox::Ok),Qt::LeftButton);
    });
    QTest::mouseClick(launch,Qt::LeftButton);
    return entered;
}

bool openAccounts(Window &window) {
    auto *tabs=window.findChild<QTabWidget*>("main_tabs");
    if (!tabs) return false;
    tabs->setCurrentIndex(1);
    auto *add=window.findChild<QPushButton*>("add_button");
    return add && waitFor([&]{return window.loaded() && window.fixtureWritable() && add->isEnabled();});
}

bool selectNewAccount(Window &window,QTableView *accounts,QTableView *projects,int books) {
    const int row=rowFor(accounts,1,"reference-new");
    if (row<0) return false;
    accounts->selectRow(row);
    return waitFor([&]{return window.loaded() && projects->isEnabled()
        && projects->model()->rowCount()==books;});
}
}

int runWorkspaceRegistryTest(Window &window) {
    if (!openAccounts(window)) return 101;
    auto *accounts=window.findChild<QTableView*>("accounts_table");
    auto *projects=window.findChild<QTableView*>("projects_table");
    auto *status=window.findChild<QLabel*>("status");
    if (!accounts || !projects || !status) return 102;
    const auto rejected=[&]{return status->text().startsWith("Не сохранено:");};
    const auto accountButton="add_button", accountDialog="local_account_dialog";
    if (!fill(window,accountButton,accountDialog,"https://tl.rulate.ru/users/900000003","reference-new",true,true)
        || accounts->model()->rowCount()!=2) return 103;
    if (!fill(window,accountButton,accountDialog,"https://tl.rulate.ru/users/900000001","reference-new",true)
        || !waitFor(rejected) || accounts->model()->rowCount()!=2) return 104;
    if (!fill(window,accountButton,accountDialog,"https://tl.rulate.ru/users/900000003","reference-new",true)
        || !waitFor([&]{return window.loaded() && accounts->model()->rowCount()==3
            && projects->isEnabled() && projects->model()->rowCount()==0;})) return 105;
    const int owner=rowFor(accounts,1,"reference-new");
    if (owner<0 || accounts->selectionModel()->selectedRows(0).size()!=1
        || accounts->selectionModel()->selectedRows(0).front().row()!=owner
        || accounts->model()->index(owner,3).data().toString()!="Не входили") return 106;
    const auto projectButton="add_project_button", projectDialog="local_project_dialog";
    if (!fill(window,projectButton,projectDialog,"https://tl.rulate.ru/book/900001","Duplicate",false)
        || !waitFor(rejected) || projects->model()->rowCount()!=0) return 107;
    if (!fill(window,projectButton,projectDialog,"https://tl.rulate.ru/book/900005","Новый проект",false)
        || !waitFor([&]{return window.loaded() && projects->isEnabled() && projects->model()->rowCount()==1;})) return 108;
    if (projects->model()->index(0,4).data().toInt()!=900005
        || projects->model()->index(0,1).data().toString()!="Новый проект"
        || accounts->model()->index(owner,2).data().toInt()!=1) return 109;
    return 0;
}

int runWorkspaceRegistryReopen(Window &window) {
    if (!openAccounts(window)) return 111;
    auto *accounts=window.findChild<QTableView*>("accounts_table");
    auto *projects=window.findChild<QTableView*>("projects_table");
    if (!accounts || !projects || !selectNewAccount(window,accounts,projects,1)) return 112;
    return projects->model()->index(0,4).data().toInt()==900005
        && projects->model()->index(0,1).data().toString()=="Новый проект" ? 0 : 113;
}
