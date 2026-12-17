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

QString chooseRulateDriver(const QString &workspace,QWidget *parent) {
    const auto approved=approvedRulateDriver(workspace);
    if (!approved.isEmpty()) return approved;
    const auto selected=QFileDialog::getOpenFileName(parent,
        "Выберите доверенный ChromeDriver (однократная настройка)", suggestedRulateDriver());
    if (selected.isEmpty()) return {};
    if (!rememberRulateDriver(workspace,selected)) {
        QMessageBox::warning(parent,"ChromeDriver","Не удалось сохранить проверенный путь к драйверу.");
        return {};
    }
    return approvedRulateDriver(workspace);
}
