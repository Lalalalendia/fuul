//! One explicitly approved ChromeDriver per ordinary FUUL workspace.
#include "rulate_driver_choice.h"
#include "workspace_legacy_profile.h"
#include <QCryptographicHash>
#include <QDir>
#include <QFile>
#include <QFileDialog>
#include <QFileInfo>
#include <QJsonDocument>
#include <QJsonObject>
#include <QMessageBox>
#include <QSaveFile>
#include <QStandardPaths>
#include <QApplication>
#include <QElapsedTimer>
#include <QProcess>
#include <QProgressDialog>
#include <QRegularExpression>
#include <QSettings>

namespace {
QString settingsPath(const QString &workspace) {
    const QFileInfo root(workspace);
    if (!root.isAbsolute() || !root.isDir() || root.isSymLink()
        || (root.fileName()!="fuul-native-workspace" && !isLiveWorkspace(workspace))) return {};
    return QDir(root.canonicalFilePath()).filePath(".fuul-rulate-driver.json");
}

QByteArray fingerprint(const QString &path) {
    const QFileInfo info(path);
    if (!info.isAbsolute() || !info.isFile() || info.isSymLink()
        || info.size()<=0 || info.size()>128LL*1024*1024) return {};
    QFile file(path);
    QCryptographicHash hash(QCryptographicHash::Sha256);
    if (!file.open(QIODevice::ReadOnly) || !hash.addData(&file)) return {};
    return hash.result().toHex();
}

QString canonicalExecutable(const QString &path) {
    const QFileInfo info(path);
    if (!info.isAbsolute() || !info.isFile() || info.isSymLink()) return {};
    const auto canonical=info.canonicalFilePath();
    if (canonical.isEmpty()) return {};
#ifdef Q_OS_WIN
    if (!canonical.endsWith(".exe",Qt::CaseInsensitive)) return {};
#else
    if (!QFileInfo(canonical).isExecutable()) return {};
#endif
    return canonical;
}
}

QString approvedRulateDriver(const QString &workspace) {
    const auto path=settingsPath(workspace);
    if (path.isEmpty()) return {};
    const QFileInfo info(path);
    if (!info.isFile() || info.isSymLink() || info.size()>16384) return {};
    QFile file(path);
    if (!file.open(QIODevice::ReadOnly)) return {};
    const auto record=QJsonDocument::fromJson(file.read(16385)).object();
    const auto driver=canonicalExecutable(record["path"].toString());
    const auto hash=fingerprint(driver);
    if (record["schema"].toInt()!=1 || driver.isEmpty() || hash.isEmpty()
        || record["sha256"].toString().toLatin1()!=hash) return {};
    return driver;
}

bool rememberRulateDriver(const QString &workspace,const QString &selected) {
    const auto path=settingsPath(workspace);
    const auto driver=canonicalExecutable(selected);
    const auto hash=fingerprint(driver);
    if (path.isEmpty() || QFileInfo(path).isSymLink() || driver.isEmpty() || hash.isEmpty()) return false;
    QSaveFile file(path);
    file.setDirectWriteFallback(false);
    if (!file.open(QIODevice::WriteOnly)) return false;
    const auto bytes=QJsonDocument(QJsonObject{{"schema",1},{"path",driver},
        {"sha256",QString::fromLatin1(hash)}}).toJson(QJsonDocument::Compact);
    return file.write(bytes)==bytes.size() && file.commit();
}

QString suggestedRulateDriver() {
    // This is a suggestion, not a trust decision. The user must confirm
    // the executable once; its exact SHA-256 is then remembered.
#ifdef Q_OS_WIN
    return canonicalExecutable(QStandardPaths::findExecutable("chromedriver.exe"));
#else
    return canonicalExecutable(QStandardPaths::findExecutable("chromedriver"));
#endif
}

namespace {
QString installedChromeVersion() {
    const QRegularExpression version(R"(\b(\d{1,9}\.\d{1,9}\.\d{1,9}\.\d{1,9})\b)");
#ifdef Q_OS_WIN
    for (const auto &key : {
        "HKEY_CURRENT_USER\\Software\\Google\\Chrome\\BLBeacon",
        "HKEY_LOCAL_MACHINE\\Software\\Google\\Chrome\\BLBeacon",
        "HKEY_LOCAL_MACHINE\\Software\\WOW6432Node\\Google\\Chrome\\BLBeacon"}) {
        const auto value=QSettings(key,QSettings::NativeFormat).value("version").toString();
        const auto match=version.match(value);
        if (match.hasMatch()) return match.captured(1);
    }
#else
    for (const auto &path : {"/usr/bin/google-chrome", "/opt/google/chrome/google-chrome"}) {
        if (!QFileInfo(path).isExecutable()) continue;
        QProcess chrome;
        chrome.start(path,{"--version"});
        if (chrome.waitForFinished(5000) && chrome.exitCode()==0) {
            const auto match=version.match(QString::fromUtf8(chrome.readAllStandardOutput()));
            if (match.hasMatch()) return match.captured(1);
        }
    }
#endif
    return {};
}

QString automaticDriver(const QString &workspace,QWidget *parent,QString &error) {
    if (!isLiveWorkspace(workspace)) return {};
    const auto version=installedChromeVersion();
    if (version.isEmpty()) {
        error="Не удалось определить версию установленного Google Chrome.";
        return {};
    }
#ifdef Q_OS_WIN
    const auto name=QStringLiteral("desktop_read_bridge.exe");
#else
    const auto name=QStringLiteral("desktop_read_bridge");
#endif
    QProcess process;
    QProgressDialog progress("Подбор совместимого ChromeDriver…",QString(),0,0,parent);
    progress.setCancelButton(nullptr);
    progress.setWindowModality(Qt::ApplicationModal);
    progress.setMinimumDuration(350);
    process.start(QDir(QCoreApplication::applicationDirPath()).filePath(name),
                  {"--prepare-rulate-driver",workspace,version});
    if (!process.waitForStarted(5000)) {
        error="Не удалось запустить модуль настройки ChromeDriver.";
        return {};
    }
    QElapsedTimer clock;
    clock.start();
    while (process.state()!=QProcess::NotRunning && clock.elapsed()<155000) {
        process.waitForFinished(100);
        QCoreApplication::processEvents(QEventLoop::ExcludeUserInputEvents);
    }
    if (process.state()!=QProcess::NotRunning) {
        process.kill();
        process.waitForFinished(3000);
        error="Превышено время загрузки ChromeDriver.";
        return {};
    }
    if (process.exitStatus()!=QProcess::NormalExit || process.exitCode()!=0) {
        error=QString::fromUtf8(process.readAllStandardError()).trimmed().left(500);
        return {};
    }
    const auto json=QJsonDocument::fromJson(process.readAllStandardOutput()).object();
    auto driver=QDir::fromNativeSeparators(json["driver"].toString());
#ifdef Q_OS_WIN
    if (driver.startsWith("//?/UNC/")) driver="//"+driver.mid(8);
    else if (driver.startsWith("//?/")) driver=driver.mid(4);
#endif
    const auto candidate=canonicalExecutable(driver);
    const auto cache=QFileInfo(QDir(workspace).filePath(".fuul-browser-tools")).canonicalFilePath();
    if (candidate.isEmpty() || cache.isEmpty()
        || !candidate.startsWith(cache+"/",Qt::CaseInsensitive)) {
        error="Получен неподтверждённый путь ChromeDriver.";
        return {};
    }
    return candidate;
}
}

QString chooseRulateDriver(const QString &workspace,QWidget *parent) {
    QString error;
    const auto automatic=automaticDriver(workspace,parent,error);
    if (!automatic.isEmpty()) return automatic;
    const auto approved=approvedRulateDriver(workspace);
    if (!approved.isEmpty()) return approved;
    if (!error.isEmpty())
        QMessageBox::information(parent,"ChromeDriver","Автоматическая настройка не завершена.\n"+error+
            "\nМожно указать совместимый ChromeDriver вручную.");
    const auto selected=QFileDialog::getOpenFileName(parent,
        "Выберите доверенный ChromeDriver (однократная настройка)", suggestedRulateDriver());
    if (selected.isEmpty()) return {};
    if (!rememberRulateDriver(workspace,selected)) {
        QMessageBox::warning(parent,"ChromeDriver","Не удалось сохранить проверенный путь к драйверу.");
        return {};
    }
    return approvedRulateDriver(workspace);
}
