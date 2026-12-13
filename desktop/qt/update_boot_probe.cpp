//! Actual rendered GUI and joined read-only data startup receipt.
#include "window.h"
#include "project_card.h"
#include "owned_read_process.h"
#include "build_version.h"
#include <QApplication>
#include <QAction>
#include <QMenu>
#include <QMessageBox>
#include <QAbstractButton>
#include <QDir>
#include <QSaveFile>
#include <QFile>
#include <QFileInfo>
#include <QJsonDocument>
#include <QPixmap>
#include <QRegularExpression>
#include <QTest>
#include <functional>
#include <cstdio>

namespace {
bool await(const std::function<bool()> &condition, qint64 budgetMs = 15000) {
    QElapsedTimer elapsed;
    elapsed.start();
    while (!condition() && elapsed.elapsed() < budgetMs) QTest::qWait(20);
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

void Window::restrictSupervisedSession() {
    // The audited card helpers are one-shot local read processes only.
    // The separate network updater dialog remains disabled in this session.
    OwnedReadProcess::beginSupervised(backend_.program(), backend_.arguments().front());
    if (auto *settings = buttons_.value("settings_button", nullptr)) settings->setEnabled(false);
}

bool Window::shutdownReaderForHealth() {
    poll_.stop();
    disconnect(&backend_, nullptr, this, nullptr);
    if (backend_.state() != QProcess::Running) return false;
    backend_.closeWriteChannel();
    if (backend_.state() != QProcess::NotRunning && !backend_.waitForFinished(8000)
        && backend_.state() != QProcess::NotRunning) return false;
    return backend_.exitStatus() == QProcess::NormalExit && backend_.exitCode() == 0;
}

namespace {
bool ticketMatches(const QString &path, const QString &nonce) {
    const QFileInfo info(path);
    if (!info.isFile() || info.isSymLink() || info.size() != 32) return false;
    QFile file(path);
    return file.open(QIODevice::ReadOnly) && file.read(33) == nonce.toLatin1();
}

bool publishReceipt(const QString &path, const QJsonObject &result) {
    if (QFileInfo::exists(path)) return false;
    QSaveFile file(path);
    const auto bytes = QJsonDocument(result).toJson(QJsonDocument::Compact);
    return file.open(QIODevice::WriteOnly) && file.write(bytes) == bytes.size() && file.commit();
}

bool writeApply(const QDir &pending, const QString &nonce) {
    const auto path = pending.filePath("apply");
    if (QFileInfo::exists(path)) return false;
    QSaveFile file(path);
    const auto bytes = nonce.toLatin1();
    return file.open(QIODevice::WriteOnly) && file.write(bytes) == bytes.size() && file.commit();
}

bool auxiliaryReady(Window &window) {
    for (auto *dialog : window.findChildren<QDialog *>())
        if (dialog->isVisible()) return false;
    return window.collectionIdle() && OwnedReadProcess::allStopped();
}

bool exerciseReadOnlyCard(Window &window, const QDir &pending, const QString &nonce) {
    auto *projects = window.findChild<QTableView *>("projects_table");
    if (!projects || projects->model()->rowCount() == 0) return false;
    const auto index = projects->model()->index(0, 1);
    if (!index.isValid()) return false;
    projects->scrollTo(index);
    const auto point = projects->visualRect(index).center();
    const int initial = OwnedReadProcess::successfulExits();
    QTest::mouseClick(projects->viewport(), Qt::LeftButton, Qt::NoModifier, point);
    QTest::mouseDClick(projects->viewport(), Qt::LeftButton, Qt::NoModifier, point);
    ProjectCard *card = nullptr;
    if (!await([&] {
        auto *dialog = window.findChild<QDialog *>("project_card");
        card = dialog ? static_cast<ProjectCard *>(dialog) : nullptr;
        return card && card->isVisible() && card->loaded();
    }) || auxiliaryReady(window)) return false;
    auto *tabs = card->findChild<QTabWidget *>("card_tabs");
    if (!tabs) return false;
    const int beforeMetrics = OwnedReadProcess::successfulExits();
    tabs->setCurrentIndex(1);
    if (!await([&] {
        return OwnedReadProcess::successfulExits() > beforeMetrics && OwnedReadProcess::allStopped();
    })) return false;
    card->reject();
    if (!await([&] { return auxiliaryReady(window) && !window.findChild<QDialog *>("project_card"); }))
        return false;
    const int joined = OwnedReadProcess::successfulExits() - initial;
    return joined >= 2 && publishReceipt(pending.filePath("card-closed.json"),
        QJsonObject{{"schema",1},{"nonce",nonce},{"successful_readers",joined},{"blocked_while_card_open",true}});
}

QAction *preparedAction(Window &window, const QDir &pending, const QString &nonce, const QString &offer) {
    if (!QRegularExpression("^[0-9]+\\.[0-9]+\\.[0-9]+$").match(offer).hasMatch()) return nullptr;
    auto *settings = window.findChild<QPushButton *>("settings_button");
    if (!settings || !settings->menu()) return nullptr;
    auto *menu = settings->menu();
    for (auto *action : menu->actions()) action->setEnabled(false);
    auto *action = menu->addAction(QObject::tr("Установить подготовленное обновление %1…").arg(offer));
    action->setObjectName("applyPreparedUpdate");
    QObject::connect(action, &QAction::triggered, &window, [&window, pending, nonce, offer] {
        if (!auxiliaryReady(window)) {
            QMessageBox::information(&window, QObject::tr("Обновление FUUL"),
                QObject::tr("Закройте карточки и дождитесь завершения локальных операций."));
            return;
        }
        QMessageBox consent(QMessageBox::Question, QObject::tr("Обновление FUUL"),
            QObject::tr("Установить проверенную версию %1? Программа будет закрыта и запущена снова.").arg(offer),
            QMessageBox::Yes | QMessageBox::No, &window);
        consent.setDefaultButton(QMessageBox::No);
        // Only the nonce-bound disposable CI fixture drives this real dialog.
        if (ticketMatches(pending.filePath("test-update"), nonce)) {
            QTimer::singleShot(0, &consent, [&consent] {
                QTest::mouseClick(consent.button(QMessageBox::Yes), Qt::LeftButton);
            });
        }
        if (consent.exec() != QMessageBox::Yes || !auxiliaryReady(window)) return;
        if (writeApply(pending, nonce)) {
            window.setEnabled(false);
            if (!OwnedReadProcess::beginDrain()) {
                QApplication::exit(36);
                return;
            }
            window.close();
        } else QMessageBox::critical(&window, QObject::tr("Обновление FUUL"),
                                   QObject::tr("Не удалось передать запрос установщику."));
    });
    settings->setEnabled(true);
    return action;
}

bool liveSession(Window &window, const QString &receipt, const QString &nonce, QJsonObject result,
                 const QString &offer) {
    const QDir pending = QFileInfo(receipt).dir();
    window.setEnabled(false);
    if (!publishReceipt(pending.filePath("ready.json"), result)) {
        std::fputs("HOLD: failed to publish live readiness\n", stderr);
        return false;
    }
    // Readiness and signed-tree confirmation are different operations.
    // The supervisor hashes both generations and syncs the journal while
    // this window is disabled; do not apply the 15 s UI-loading budget.
    if (!await([&] {
            return ticketMatches(pending.filePath("continue"), nonce)
                || ticketMatches(pending.filePath("reject"), nonce);
        }, 180000)) {
        std::fputs("HOLD: timed out waiting for supervisor decision\n", stderr);
        return false;
    }
    if (ticketMatches(pending.filePath("reject"), nonce)) {
        std::fputs("Live generation rejected by supervisor\n", stderr);
        return false;
    }
    if (!window.isVisible()) {
        std::fputs("HOLD: live window closed before supervisor admission\n", stderr);
        return false;
    }
    QAction *action = offer.isEmpty() ? nullptr : preparedAction(window, pending, nonce, offer);
    if (!offer.isEmpty() && !action) return false;
    window.setEnabled(true);
    QTimer close;
    bool testTriggered = false, cardTestTriggered = false;
    QObject::connect(&close, &QTimer::timeout, &window, [&] {
        // Explicit disposable CI tickets; never an arbitrary path or PID.
        if (ticketMatches(pending.filePath("test-close"), nonce)) window.close();
        else if (!cardTestTriggered && ticketMatches(pending.filePath("test-card"), nonce)) {
            cardTestTriggered = true;
            close.stop();
            if (!exerciseReadOnlyCard(window, pending, nonce)) QApplication::exit(36);
            else close.start(100);
        } else if (action && !testTriggered && ticketMatches(pending.filePath("test-update"), nonce)) {
            testTriggered = true;
            action->trigger();
        }
    });
    close.start(100);
    return QApplication::exec() == 0;
}
}

int runUpdateBootProbe(Window &window, const QString &database, const QString &receipt, const QString &nonce, bool live, const QString &offer) {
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
    QJsonObject result{{"schema",1},{"nonce",nonce},{"version",FUUL_DESKTOP_BUILD_VERSION},
        {"ready",ready},{"reader_closed",false},{"accounts",accountCount},{"projects",projectCount}};
    if (live && ready) ready = liveSession(window, receipt, nonce, result, offer);
    // No receipt if the reader failed to exit cleanly. The launcher retains
    // its pending marker and cannot initiate a potentially unsafe rollback.
    window.setEnabled(false);
    if (live && !OwnedReadProcess::beginDrain()) {
        std::fputs("HOLD: auxiliary read process quiescence not proved\n", stderr);
        return 36;
    }
    if (!window.shutdownReaderForHealth()) {
        std::fputs("HOLD: native reader did not exit normally\n", stderr);
        return 33;
    }
    window.hide();
    result["ready"] = ready;
    result["reader_closed"] = true;
    const auto bytes = QJsonDocument(result).toJson(QJsonDocument::Compact);
    QFile file(receipt);
    if (!file.open(QIODevice::WriteOnly | QIODevice::NewOnly)
        || file.write(bytes) != bytes.size() || !file.flush()) return 34;
    file.close();
    return file.error() == QFileDevice::NoError ? 0 : 35;
}
