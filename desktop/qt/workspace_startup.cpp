#include "workspace_startup.h"
#include "workspace_legacy_profile.h"
#include "workspace_registry_test.h"
#include "workspace_keys_dialog.h"
#include "window.h"
#include <QApplication>
#include <QAbstractButton>
#include <QDir>
#include <QElapsedTimer>
#include <QFileDialog>
#include <QFileInfo>
#include <QInputDialog>
#include <QPushButton>
#include <QMessageBox>
#include <QProgressDialog>
#include <QStandardPaths>
#include <QTest>

namespace {
int fail(bool test, const QString &message) {
    if (test) qCritical("%s", qPrintable(message));
    else QMessageBox::critical(nullptr, "FUUL", message);
    return 2;
}

QString readerPath() {
#ifdef Q_OS_WIN
    const auto name = QStringLiteral("desktop_read_bridge.exe");
#else
    const auto name = QStringLiteral("desktop_read_bridge");
#endif
    return QDir(QCoreApplication::applicationDirPath()).filePath(name);
}

bool bridgeCommand(const QString &bridge, const QStringList &arguments,
                   bool importing, bool test, QString &error) {
    QProcess process;
    QProgressDialog progress("FUUL: подготовка отдельной рабочей копии…", QString(), 0, 0);
    progress.setCancelButton(nullptr);
    progress.setWindowModality(Qt::ApplicationModal);
    progress.setMinimumDuration(0);
    if (importing && !test) progress.show();
    process.start(bridge, arguments);
    if (!process.waitForStarted(10000)) {
        error = process.errorString();
        return false;
    }
    // A large library may take time to copy. Repaint the startup dialog,
    // but do not admit a second import or interrupt a filesystem operation.
    while (process.state() != QProcess::NotRunning) {
        process.waitForFinished(100);
        QCoreApplication::processEvents(QEventLoop::ExcludeUserInputEvents);
    }
    if (process.exitStatus() != QProcess::NormalExit || process.exitCode() != 0) {
        error = QString::fromUtf8(process.readAllStandardError()).trimmed().left(2000);
        if (error.isEmpty()) error = "Не удалось подготовить или открыть локальную копию.";
        return false;
    }
    return true;
}

QString chooseSource() {
    const auto found = legacyProfileCandidates();
    const QString manual = "Указать другую папку…";
    QString folder;
    if (found.size() == 1) {
        folder = found.first();
    } else if (found.size() > 1) {
        auto choices = found;
        choices.append(manual);
        bool accepted = false;
        const auto choice = QInputDialog::getItem(
            nullptr, "Найдены данные FullCycleApp",
            "Найдено несколько папок. Выберите актуальные данные:",
            choices, 0, false, &accepted);
        if (!accepted) return {};
        if (choice != manual) folder = choice;
    }
    for (;;) {
        if (folder.isEmpty()) {
            folder = QFileDialog::getExistingDirectory(
                nullptr, "Выберите папку данных старой FullCycleApp",
                found.isEmpty() ? QDir::homePath() : found.first());
            if (folder.isEmpty()) return {};
        }
        QMessageBox confirm(QMessageBox::Question, "Создание рабочей копии",
            "Папка старых данных:\n" + QDir::toNativeSeparators(folder) +
            "\n\nЗакройте старую программу и все её фоновые процессы.\n\n"
            "FUUL создаст отдельную локальную копию книг и настроек. "
            "Исходная папка останется без изменений. Старые бэкапы и история "
            "диагностики останутся в источнике.\n\n"
            "Это предварительная версия. Локальные операции выполняются в копии. "
            "Перевод Gemini требует отдельного утверждения задания и разрешения отправки; "
            "публикация Rulate требует отдельного подтверждения, сетевой сбор и автообновление остаются ограниченными.\n\n"
            "Продолжить?", QMessageBox::Cancel);
        confirm.setTextFormat(Qt::PlainText);
        auto *use = confirm.addButton("Создать копию", QMessageBox::AcceptRole);
        auto *other = confirm.addButton("Выбрать другую папку", QMessageBox::ActionRole);
        confirm.setDefaultButton(QMessageBox::Cancel);
        confirm.exec();
        if (confirm.clickedButton() == use) return folder;
        if (confirm.clickedButton() != other) return {};
        folder.clear();
    }
}

int reopenTest(Window &window) {
    auto *tabs = window.findChild<QTabWidget*>("main_tabs");
    auto *projects = window.findChild<QTableView*>("projects_table");
    if (!tabs || !projects) return 11;
    tabs->setCurrentIndex(1);
    QElapsedTimer clock;
    clock.start();
    while ((!window.loaded() || projects->model()->rowCount() != 3) && clock.elapsed() < 15000)
        QTest::qWait(25);
    if (!window.loaded() || !window.fixtureWritable() || projects->model()->rowCount() != 3)
        return 12;
    const auto first = projects->model()->index(0, 0);
    if (!first.data(Qt::UserRole + 2).toBool()
        || projects->model()->index(0, 4).data().toInt() != 900001)
        return 13;
    return 0;
}
}

int runWorkspace(const QString &testRoot) {
    const bool test = !testRoot.isEmpty();
    if (test && QFileInfo::exists(QDir(testRoot).filePath("legacy-discovery-test")))
        return runLegacyDiscoveryTest(testRoot);
    QCoreApplication::setOrganizationName("FUUL");
    QCoreApplication::setApplicationName("FUUL Preview");
    const auto base = test ? testRoot
        : QStandardPaths::writableLocation(QStandardPaths::AppLocalDataLocation);
    const auto reader = readerPath();
    if (!QFileInfo(reader).isFile())
        return fail(test, "В папке программы отсутствует desktop_read_bridge.");
    if (base.isEmpty() || !QDir().mkpath(base))
        return fail(test, "Не удалось открыть пользовательскую папку FUUL.");

    const auto workspace = QDir(base).filePath("fuul-native-workspace");
    const QFileInfo target(workspace);
    const bool fresh = !target.exists() && !target.isSymLink();
    QString error;
    if (fresh) {
        const auto source = test ? QDir(base).filePath("fuul-native-source") : chooseSource();
        if (source.isEmpty()) return 0;
        if (!bridgeCommand(reader, {"--import-workspace", source, workspace}, true, test, error))
            return fail(test, "Импорт не завершён. Исходные данные не заменялись.\n" + error);
    }
    if (!bridgeCommand(reader, {"--check-workspace", workspace}, false, test, error))
        return fail(test, "Локальная копия не готова. Не удаляйте исходную базу.\n" + workspace + "\n" + error);

    const auto database = QFileInfo(QDir(workspace).filePath("projects.sqlite3")).canonicalFilePath();
    if (database.isEmpty()) return fail(test, "Не найдена база локальной копии.");
    qputenv("FULL_CYCLE_DATA_DIR", QFileInfo(workspace).canonicalFilePath().toUtf8());
    Window window(QFileInfo(reader).canonicalFilePath(), database, false, true);
    window.enableWorkspaceRegistry();
    window.setWindowTitle("FUUL — локальная копия (предварительная версия)");
    window.show();
    if (test) {
        if (QFileInfo::exists(QDir(base).filePath("auto-recovery-test")))
            return runWorkspaceAutomationRecoveryTest(window);
        if (QFileInfo::exists(QDir(base).filePath("batch-test")))
            return runBatchTest(window, QDir(base).filePath("evidence/batch"));
        if (QFileInfo::exists(QDir(base).filePath("publication-workspace-test")))
            return runWorkspaceGlossaryTest(window, base, false, false, true);
        if (QFileInfo::exists(QDir(base).filePath("glossary-generation-test")))
            return runWorkspaceGlossaryTest(window, base, false, true);
        if (QFileInfo::exists(QDir(base).filePath("glossary-exchange-test")))
            return runWorkspaceGlossaryTest(window, base, false);
        if (QFileInfo::exists(QDir(base).filePath("glossary-exchange-reopen")))
            return runWorkspaceGlossaryTest(window, base, true);
        if (QFileInfo::exists(QDir(base).filePath("keys-test")))
            return runWorkspaceKeysTest(window, false);
        if (QFileInfo::exists(QDir(base).filePath("keys-reopen")))
            return runWorkspaceKeysTest(window, true);
        if (fresh) return runReferenceTest(window, QDir(base).filePath("evidence/initial"));
        if (QFileInfo::exists(QDir(base).filePath("erolate-ui-test"))) return runWorkspaceErolateTest(window);
        if (QFileInfo::exists(QDir(base).filePath("monitor-flag-test"))) return runWorkspaceMonitorFlagTest(window,false);
        if (QFileInfo::exists(QDir(base).filePath("monitor-flag-reopen"))) return runWorkspaceMonitorFlagTest(window,true);
        if (QFileInfo::exists(QDir(base).filePath("registry-test"))) return runWorkspaceRegistryTest(window);
        if (QFileInfo::exists(QDir(base).filePath("source-test"))) return runWorkspaceSourceTest(window, base, false);
        if (QFileInfo::exists(QDir(base).filePath("source-reopen"))) return runWorkspaceSourceTest(window, base, true);
        if (QFileInfo::exists(QDir(base).filePath("registry-reopen"))) return runWorkspaceRegistryReopen(window);
        return reopenTest(window);
    }
    // The existing Books tab is still a placeholder. Start this preview on
    // the useful original Accounts + Projects surface, without redesigning it.
    if (auto *tabs = window.findChild<QTabWidget*>("main_tabs")) tabs->setCurrentIndex(1);
    return QApplication::exec();
}
