//! Exercise the real main window and real Rust updater child together.
#include "window.h"
#include "../updater-qt/update_dialog.h"
#include <QAction>
#include <QDir>
#include <QFile>
#include <QMenu>
#include <QTest>
#include <functional>
#include <cstdio>

namespace {
bool await(const std::function<bool()> &condition) {
    QElapsedTimer elapsed;
    elapsed.start();
    while (!condition() && elapsed.elapsed() < 15000) QTest::qWait(20);
    return condition();
}
}

int runIntegratedUpdateTest(Window &window, const QString &output) {
    if (!await([&] { return window.loaded(); })) return 20;
    auto *tabs = window.findChild<QTabWidget *>("main_tabs");
    auto *settings = window.findChild<QPushButton *>("settings_button");
    auto *accounts = window.findChild<QTableView *>("accounts_table");
    auto *projects = window.findChild<QTableView *>("projects_table");
    if (!tabs || !settings || !accounts || !projects || !settings->menu()) return 21;
    tabs->setCurrentIndex(1);
    if (tabs->count() != 4 || !settings->isEnabled() || accounts->model()->rowCount() == 0) return 22;
    accounts->selectRow(0);
    if (!await([&] { return window.loaded() && projects->isEnabled() && projects->model()->rowCount() > 0; })) return 23;
    const int accountCount = accounts->model()->rowCount();
    const int projectCount = projects->model()->rowCount();
    auto *action = settings->menu()->findChild<QAction *>("openUpdater");
    if (!action || !action->isEnabled()) return 24;
    if (!QDir().mkpath(output) || !window.grab().save(QDir(output).filePath("00-main.png"))) return 25;
    action->trigger();
    auto *dialog = dynamic_cast<UpdateDialog *>(window.findChild<QDialog *>("fuulUpdateDialog", Qt::FindDirectChildrenOnly));
    if (!dialog || !dialog->isVisible()) return 26;
    // Keep ownership until the standalone reference test has inspected the
    // confirmed close. Normal GUI usage retains WA_DeleteOnClose.
    dialog->setAttribute(Qt::WA_DeleteOnClose, false);
    const int result = runUpdateReferenceTest(*dialog, output);
    delete dialog;
    if (result != 0) return result;
    if (!await([&] { return window.loaded() && window.isVisible() && projects->isEnabled(); })) return 27;
    if (accountCount != accounts->model()->rowCount() || projectCount != projects->model()->rowCount()) return 28;
    if (!window.grab().save(QDir(output).filePath("03-main-restored.png"))) return 29;
    const QByteArray receipt = "PASS integrated Qt settings update action, real Rust bridge, clean close and preserved main view\n";
    QFile file(QDir(output).filePath("integration-result.txt"));
    if (!file.open(QIODevice::WriteOnly | QIODevice::NewOnly)
        || file.write(receipt) != receipt.size() || !file.flush()) return 30;
    file.close();
    if (file.error() != QFileDevice::NoError) return 31;
    std::fputs(receipt.constData(), stdout);
    std::fflush(stdout);
    return 0;
}
