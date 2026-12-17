#include <QPixmap>
#include "workspace_startup.h"
#include "workspace_legacy_profile.h"
#include "workspace_registry_test.h"
#include "workspace_keys_dialog.h"
#include "window.h"
#include <QApplication>
#include <QAbstractButton>
#include <QDir>
#include <QElapsedTimer>
#include <QFile>
#include <QFileDialog>
#include <QFileInfo>
#include <QInputDialog>
#include <QPushButton>
#include <QMessageBox>
#include <QProgressDialog>
#include <QSaveFile>
#include <QStandardPaths>
#include <QTest>
#include <QJsonDocument>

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
    QProgressDialog progress("FUUL: проверка профиля и SQLite…", QString(), 0, 0);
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
        if (error.isEmpty()) error = "Не удалось проверить или открыть профиль.";
        return false;
    }
    return true;
}

QString dataFolder(const QString &selected) {
    if (selected.isEmpty()) return {};
    const QFileInfo direct(selected);
    if (!direct.isDir() || direct.isSymLink()) return {};
    for (const auto &path : {direct.absoluteFilePath(), QDir(selected).filePath("data")}) {
        const QFileInfo folder(path);
        const QFileInfo db(QDir(path).filePath("projects.sqlite3"));
        if (folder.isDir() && !folder.isSymLink() && db.isFile() && !db.isSymLink())
            return folder.absoluteFilePath();
    }
    return {};
}

QString chooseSource(const QString &base) {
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
        folder = dataFolder(folder);
        if (folder.isEmpty()) {
            QMessageBox::warning(nullptr, "FUUL", "В выбранной папке нет projects.sqlite3.");
            continue;
        }
        QString text = "Рабочая папка:\n" + QDir::toNativeSeparators(folder) +
            "\n\nFUUL будет использовать существующие книги, переводы и настройки прямо в этой папке. "
            "Копия библиотеки не создаётся. Изменения будут сохраняться в исходной базе.\n\n"
            "Закройте старую FullCycleApp и её фоновые процессы. "
            "Не запускайте старую версию, пока открыта новая: старая программа не поддерживает блокировку FUUL.";
        if (!base.isEmpty() && QFileInfo::exists(QDir(base).filePath("fuul-native-workspace"))) {
            text += "\n\nПрежняя тестовая копия останется на месте и не будет объединена автоматически. "
                    "Если вы меняли данные в копии, проверьте, какой профиль актуален.";
        }
        QMessageBox confirm(QMessageBox::Question, "Открыть существующий профиль",
            text, QMessageBox::Cancel);
        confirm.setTextFormat(Qt::PlainText);
        auto *use = confirm.addButton("Открыть данные", QMessageBox::AcceptRole);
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

QString savedProfile(const QString &base) {
    if (base.isEmpty()) return {};
    const QFileInfo info(QDir(base).filePath("live-profile-path.txt"));
    QFile file(info.absoluteFilePath());
    if (!info.isFile() || info.isSymLink() || info.size()>32768
        || !file.open(QIODevice::ReadOnly)) return {};
    const auto path = QString::fromUtf8(file.read(32769)).trimmed();
    return isLiveWorkspace(path) ? dataFolder(path) : QString();
}

bool saveProfile(const QString &base, const QString &path) {
    if (base.isEmpty()) return false;
    const QFileInfo info(QDir(base).filePath("live-profile-path.txt"));
    if (info.isSymLink()) return false;
    QSaveFile file(info.absoluteFilePath());
    file.setDirectWriteFallback(false);
    if (!file.open(QIODevice::WriteOnly)) return false;
    const auto bytes = path.toUtf8() + '\n';
    return file.write(bytes)==bytes.size() && file.commit();
}

bool legacyProcessActive() {
#ifdef Q_OS_WIN
    // Best-effort detection of the original packaged application. It has no
    // cooperative FUUL lock, so the owner must still close it and all workers.
    const auto system = qEnvironmentVariable("SystemRoot");
    if (system.isEmpty()) return false;
    QProcess process;
    process.start(QDir(system).filePath("System32/tasklist.exe"),
                  {"/FI", "IMAGENAME eq FullCycleApp.exe", "/FO", "CSV", "/NH"});
    if (!process.waitForStarted(3000) || !process.waitForFinished(5000)) return false;
    return process.readAllStandardOutput().toLower().contains("\"fullcycleapp.exe\"");
#else
    const QDir proc("/proc");
    for (const auto &name : proc.entryList(QDir::Dirs | QDir::NoDotAndDotDot)) {
        bool numeric = false;
        name.toULongLong(&numeric);
        if (!numeric) continue;
        QFile file(proc.filePath(name + "/comm"));
        if (!file.open(QIODevice::ReadOnly)) continue;
        const auto exe = file.read(64).trimmed().toLower();
        if (exe=="fullcycleapp" || exe=="full_cycle_app") return true;
    }
    return false;
#endif
}

QString updaterPath() {
#ifdef Q_OS_WIN
    const auto name=QStringLiteral("fuul_update_bridge.exe");
#else
    const auto name=QStringLiteral("fuul_update_bridge");
#endif
    return QDir(QCoreApplication::applicationDirPath()).filePath(name);
}

// Return 1 when the new verified GUI was started, 0 to keep this generation,
// and -1 when a previously admitted version cannot safely be reopened.
int launchPrepared(const QString &root, QString &error) {
    if (!isLiveWorkspace(root) || !QFileInfo(updaterPath()).isFile()) return 0;
    QProcess process;
    QProgressDialog progress("FUUL: проверка подготовленного обновления…",QString(),0,0);
    progress.setCancelButton(nullptr);
    progress.setWindowModality(Qt::ApplicationModal);
    progress.setMinimumDuration(500);
    process.start(updaterPath(),{"--prepared-launch",root});
    if (!process.waitForStarted(5000)) {
        error="Не удалось запустить модуль обновления.";
        return -1;
    }
    QElapsedTimer clock;
    clock.start();
    while (process.state()!=QProcess::NotRunning && clock.elapsed()<125000) {
        process.waitForFinished(100);
        QCoreApplication::processEvents(QEventLoop::ExcludeUserInputEvents);
    }
    if (process.state()!=QProcess::NotRunning) {
        process.kill();
        process.waitForFinished(3000);
        error="Проверка обновления не завершилась. Данные не переносились.";
        return -1;
    }
    error=QString::fromUtf8(process.readAllStandardError()).trimmed().left(1500);
    if (process.exitStatus()!=QProcess::NormalExit || process.exitCode()!=0) {
        if (error.isEmpty()) error="Подготовленная версия не подтверждена.";
        return -1;
    }
    const auto reply=QJsonDocument::fromJson(process.readAllStandardOutput()).object();
    if (!reply.contains("executable")) return -1;
    if (reply["executable"].isNull()) {
        if (!error.isEmpty())
            QMessageBox::warning(nullptr,"Обновление FUUL",
                "Новая версия не прошла проверку. Продолжаем в текущей.\n"+error);
        return 0;
    }
    auto path=QDir::fromNativeSeparators(reply["executable"].toString());
#ifdef Q_OS_WIN
    if (path.startsWith("//?/UNC/")) path="//"+path.mid(8);
    else if (path.startsWith("//?/")) path=path.mid(4);
#endif
    const QFileInfo exe(path);
    if (!exe.isAbsolute() || !exe.isFile() || exe.isSymLink()
        || !QProcess::startDetached(exe.canonicalFilePath(),{"--resume-live-profile",root},exe.absolutePath())) {
        error="Проверенная версия подготовлена, но не запустилась. Старые файлы сохранены.";
        return -1;
    }
    return 1;
}

int runLiveWorkspace(const QString &base, const QString &reader, bool test,
                     const QString &explicitProfile = {}) {
    if (!test && legacyProcessActive())
        return fail(false, "Старая FullCycleApp запущена. Закройте её и фоновые процессы.");
    auto root = explicitProfile.isEmpty() ? savedProfile(base) : dataFolder(explicitProfile);
    if (!explicitProfile.isEmpty() && !isLiveWorkspace(root))
        return fail(test,"Не найден ранее открытый рабочий профиль.");
    const bool fresh = root.isEmpty();
    if (fresh) root = test ? QDir(base).filePath("legacy/data") : chooseSource(base);
    if (root.isEmpty()) return 0;
    QString error;
    if (!test) {
        const int redirect=launchPrepared(root,error);
        if (redirect>0) return 0;
        if (redirect<0) return fail(false,"Не удалось открыть подготовленное обновление.\n"+error);
    }
    if (!bridgeCommand(reader, {"--attach-live-workspace", root, "OPEN_EXISTING_PROFILE"},
                       fresh, test, error))
        return fail(test, "Не удалось открыть существующий профиль.\n" + root + "\n" + error
                    + "\nНе удаляйте журналы SQLite вручную.");
    if (!saveProfile(base, root) && !test)
        QMessageBox::warning(nullptr, "FUUL", "Путь не удалось запомнить. При следующем запуске выберите его снова.");
    const auto database = QFileInfo(QDir(root).filePath("projects.sqlite3")).canonicalFilePath();
    if (database.isEmpty()) return fail(test, "Не найдена существующая база projects.sqlite3.");
    qputenv("FULL_CYCLE_DATA_DIR", QFileInfo(root).canonicalFilePath().toUtf8());
    Window window(QFileInfo(reader).canonicalFilePath(), database, false, true, true);
    window.enableWorkspaceRegistry();
    if (!test) window.configureOrdinaryUpdates(updaterPath());
    window.setWindowTitle("FUUL — " + QDir::toNativeSeparators(root));
    window.show();
    if (test) {
        if (fresh) return runReferenceTest(window, QDir(base).filePath("evidence/initial"));
        return reopenTest(window);
    }
    if (auto *tabs = window.findChild<QTabWidget*>("main_tabs")) tabs->setCurrentIndex(1);
    return QApplication::exec();
}
}
    
int runPortableHealthCheck(const QString &database) {
    const QFileInfo db(database), reader(readerPath());
    if (!db.isAbsolute() || !db.isFile() || db.isSymLink()
        || db.fileName()!="projects.sqlite3" || !reader.isFile()
        || !isLiveWorkspace(db.absolutePath())) return 2;
    Window window(reader.canonicalFilePath(),db.canonicalFilePath(),false,false);
    window.setAttribute(Qt::WA_DontShowOnScreen);
    window.show();
    if (auto *tabs=window.findChild<QTabWidget*>("main_tabs")) tabs->setCurrentIndex(1);
    auto *accounts=window.findChild<QTableView*>("accounts_table");
    auto *projects=window.findChild<QTableView*>("projects_table");
    QElapsedTimer clock;
    clock.start();
    while (!window.loaded() && !window.failed() && clock.elapsed()<30000) QTest::qWait(25);
    bool healthy=window.loaded() && accounts && projects;
    if (healthy) {
        for (int row=0; row<accounts->model()->rowCount(); ++row) {
            if (accounts->model()->index(row,2).data().toLongLong()<=0) continue;
            accounts->selectRow(row);
            clock.restart();
            while ((!window.loaded() || !projects->isEnabled()) && !window.failed()
                   && clock.elapsed()<30000) QTest::qWait(25);
            healthy=window.loaded() && projects->isEnabled();
            break;
        }
    }
    healthy=healthy && !window.grab().isNull();
    const bool stopped=window.shutdownReaderForHealth();
    return healthy && stopped ? 0 : 2;
}

int runWorkspace(const QString &testRoot, const QString &explicitProfile) {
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
    const bool settingsAvailable = !base.isEmpty() && QDir().mkpath(base);
    if (!test)
        return runLiveWorkspace(settingsAvailable ? base : QString(), reader, false, explicitProfile);
    if (!settingsAvailable)
        return fail(test, "Не удалось открыть пользовательскую папку FUUL.");
    if (QFileInfo::exists(QDir(base).filePath("live-workspace-test")))
        return runLiveWorkspace(base, reader, true);

    // Copy-based mode remains only for the isolated historical acceptance.
    const auto workspace = QDir(base).filePath("fuul-native-workspace");
    const QFileInfo target(workspace);
    const bool fresh = !target.exists() && !target.isSymLink();
    QString error;
    if (fresh) {
        const auto source = QDir(base).filePath("fuul-native-source");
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
