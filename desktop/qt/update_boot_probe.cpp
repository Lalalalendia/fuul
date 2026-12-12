//! Actual rendered GUI and joined read-only data startup receipt.
#include "window.h"
#include "build_version.h"
#include <QDir>
#include <QFile>
#include <QFileInfo>
#include <QJsonDocument>
#include <QPixmap>
#include <QRegularExpression>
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

bool validateUpdateBootProbe(const QString &database, const QString &receipt, const QString &nonce) {
    const QFileInfo db(database), out(receipt);
    if (!db.isAbsolute() || !out.isAbsolute() || db.fileName() != "projects.sqlite3"
        || db.dir().dirName() != "fuul-native-profile" || out.fileName() != "receipt.json"
        || out.dir().dirName() != ".fuul-boot-pending"
        || !QRegularExpression("^[0-9a-f]{32}$").match(nonce).hasMatch()) return false;
    QDir dbRoot = db.dir(), outRoot = out.dir();
    if (!dbRoot.cdUp() || !outRoot.cdUp() || dbRoot.canonicalPath() != outRoot.canonicalPath()) return false;
    // The Rust supervisor holds the exact marker file locked for the
    // complete startup. Windows mandatory byte-range locks can prevent a
    // second handle from reading it. Never unlock to work around that.
    const QFileInfo profile(db.dir().filePath(".fuul-test-profile"));
    if (!profile.isFile() || profile.isSymLink() || profile.size() != 11) return false;
    QFile install(dbRoot.filePath(".fuul-install-fixture"));
    const QFileInfo ticketInfo(out.dir().filePath("admission"));
    if (!ticketInfo.isFile() || ticketInfo.isSymLink() || ticketInfo.size() != 32
        || out.exists()) return false;
    QFile ticket(ticketInfo.absoluteFilePath());
    return install.open(QIODevice::ReadOnly) && install.read(64) == "FUUL disposable installation v1\n"
        && ticket.open(QIODevice::ReadOnly) && ticket.read(33) == nonce.toLatin1();
}

bool Window::shutdownReaderForHealth() {
    poll_.stop();
    disconnect(&backend_, nullptr, this, nullptr);
    if (backend_.state() != QProcess::Running) return false;
    backend_.closeWriteChannel();
    return backend_.waitForFinished(8000) && backend_.exitStatus() == QProcess::NormalExit
        && backend_.exitCode() == 0;
}

int runUpdateBootProbe(Window &window, const QString &database, const QString &receipt, const QString &nonce) {
    if (!validateUpdateBootProbe(database, receipt, nonce)) {
        std::fputs("HOLD: disposable boot admission rejected\n", stderr);
        return 32;
    }
    auto *tabs = window.findChild<QTabWidget *>("main_tabs");
    auto *accounts = window.findChild<QTableView *>("accounts_table");
    auto *projects = window.findChild<QTableView *>("projects_table");
    bool ready = tabs && accounts && projects && await([&] { return window.loaded(); });
    if (ready) {
        tabs->setCurrentIndex(1);
        ready = accounts->model()->rowCount() > 0;
    }
    if (ready) {
        accounts->selectRow(0);
        ready = await([&] { return window.loaded() && projects->isEnabled() && projects->model()->rowCount() > 0; });
    }
    if (ready) {
        QTest::qWait(50);
        ready = window.isVisible() && !window.grab().isNull();
    }
    const int accountCount = accounts ? accounts->model()->rowCount() : 0;
    const int projectCount = projects ? projects->model()->rowCount() : 0;
    // No receipt if the reader failed to exit cleanly. The launcher retains
    // its pending marker and cannot initiate a potentially unsafe rollback.
    if (!window.shutdownReaderForHealth()) {
        std::fputs("HOLD: native reader did not exit normally\n", stderr);
        return 33;
    }
    window.hide();
    const QJsonObject result{{"schema",1},{"nonce",nonce},{"version",FUUL_DESKTOP_BUILD_VERSION},
        {"ready",ready},{"reader_closed",true},{"accounts",accountCount},{"projects",projectCount}};
    const auto bytes = QJsonDocument(result).toJson(QJsonDocument::Compact);
    QFile file(receipt);
    if (!file.open(QIODevice::WriteOnly | QIODevice::NewOnly)
        || file.write(bytes) != bytes.size() || !file.flush()) return 34;
    file.close();
    return file.error() == QFileDevice::NoError ? 0 : 35;
}
