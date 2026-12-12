#include "update_dialog.h"
#include <QDir>
#include <QLabel>
#include <QPushButton>
#include <QTest>
#include <functional>

namespace {
bool await(const std::function<bool()> &condition) {
    QElapsedTimer elapsed;
    elapsed.start();
    while (!condition() && elapsed.elapsed() < 15000) QTest::qWait(20);
    return condition();
}
}

int runUpdateReferenceTest(UpdateDialog &dialog, const QString &output) {
    auto *status = dialog.findChild<QLabel *>("updateStatus");
    auto *details = dialog.findChild<QLabel *>("updateDetails");
    auto *check = dialog.findChild<QPushButton *>("updateCheck");
    auto *download = dialog.findChild<QPushButton *>("updateDownload");
    auto *install = dialog.findChild<QPushButton *>("updateInstall");
    auto *close = dialog.findChild<QPushButton *>("updateClose");
    if (!status || !details || !check || !download || !install || !close) return 3;
    if (!await([&] { return dialog.bridgeReady() && dialog.stateName() == "idle" && check->isEnabled(); })) return 4;
    if (download->isEnabled() || install->isEnabled() || !status->text().contains("не настроен")) return 5;
    QDir dir;
    if (!dir.mkpath(output) || !dialog.grab().save(QDir(output).filePath("01-idle.png"))) return 6;
    QTest::mouseClick(check, Qt::LeftButton);
    if (!await([&] { return dialog.stateName() == "failed" && check->isEnabled(); })) return 7;
    if (!details->text().contains("HOLD") || install->isEnabled() || download->isEnabled()) return 8;
    if (!dialog.grab().save(QDir(output).filePath("02-channel-hold.png"))) return 9;
    QTest::mouseClick(close, Qt::LeftButton);
    if (!await([&] { return dialog.bridgeStopped() && !dialog.isVisible(); }) || !dialog.cleanClose()) return 10;
    qInfo("PASS real Qt updater dialog: inactive channel, check refusal, disabled installation and clean bridge close");
    return 0;
}
