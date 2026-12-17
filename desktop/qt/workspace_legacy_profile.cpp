//! Discover only the known Python runtime roots; never scan arbitrary releases.
#include "workspace_legacy_profile.h"
#include <QCoreApplication>
#include <QDir>
#include <QFileInfo>
#include <QFile>
#include <QSet>

namespace {
QString defaultData(const QString &local, const QString &home) {
#ifdef Q_OS_WIN
    if (!local.isEmpty() && QDir::isAbsolutePath(local))
        return QDir(local).filePath("FullCycleApp/data");
#else
    Q_UNUSED(local);
#endif
    return home.isEmpty() ? QString() : QDir(home).filePath(".full_cycle_app/data");
}

bool profile(const QString &path) {
    if (path.isEmpty() || !QDir::isAbsolutePath(path)) return false;
    const QFileInfo folder(path);
    const QDir dir(path);
    const QFileInfo database(dir.filePath("projects.sqlite3"));
    return folder.isDir() && !folder.isSymLink() && database.isFile()
        && !database.isSymLink() && database.size() > 0
        && !QFileInfo::exists(dir.filePath(".fuul-workspace-ready"))
        && !QFileInfo::exists(dir.filePath(".fuul-managed-profile"))
        && !QFileInfo::exists(dir.filePath(".fuul-test-profile"));
}

QStringList discover(const QString &explicitData, const QString &standardData,
                     const QString &legacyData, const QString &appDir) {
    QStringList roots{explicitData, standardData, legacyData};
    const QDir app(appDir);
    // Old portable data is safe to suggest only with an explicit old layout
    // marker. Never enumerate arbitrary siblings, old backups or disks.
    if (!appDir.isEmpty() && (QFileInfo::exists(app.filePath("portable.flag"))
        || QFileInfo(app.filePath("FullCycleApp.exe")).isFile())) {
        roots.append(app.filePath("data"));
        QDir parent(app.absolutePath());
        if (parent.cdUp() && parent.dirName().compare("dist", Qt::CaseInsensitive) == 0
            && parent.cdUp()) roots.append(parent.filePath("data"));
    }
    QStringList found;
    QSet<QString> seen;
    for (const auto &raw : roots) {
        if (raw.trimmed().isEmpty()) continue;
        const auto path = QDir::cleanPath(QDir::fromNativeSeparators(raw.trimmed()));
        if (!profile(path)) continue;
        auto key = QFileInfo(path).canonicalFilePath();
        if (key.isEmpty()) continue;
#ifdef Q_OS_WIN
        key = key.toCaseFolded();
#endif
        if (seen.contains(key)) continue;
        seen.insert(key);
        // Keep the original absolute path; the bridge validates it again.
        found.append(path);
    }
    return found;
}
}

bool isLiveWorkspace(const QString &root) {
    const QFileInfo folder(root);
    const QFileInfo marker(QDir(root).filePath(".fuul-live-profile"));
    QFile file(marker.absoluteFilePath());
    return folder.isAbsolute() && folder.isDir() && !folder.isSymLink()
        && marker.isFile() && !marker.isSymLink() && marker.size()==21
        && file.open(QIODevice::ReadOnly) && file.read(32)=="FUUL live profile v1\n";
}

QStringList legacyProfileCandidates() {
    return discover(qEnvironmentVariable("FULL_CYCLE_DATA_DIR"),
                    defaultData(qEnvironmentVariable("LOCALAPPDATA"), QDir::homePath()),
                    qEnvironmentVariable("FULL_CYCLE_LEGACY_DATA_DIR"),
                    QCoreApplication::applicationDirPath());
}

int runLegacyDiscoveryTest(const QString &root) {
    const QDir dir(root);
    const auto local = dir.filePath("LocalAppData");
    const auto home = dir.filePath("home");
    const auto standard = QDir::cleanPath(defaultData(local, home));
    const auto homeFallback = QDir::cleanPath(defaultData({}, home));
    const auto explicitData = dir.filePath("explicit/data");
    const auto legacy = dir.filePath("legacy/data");
    const auto portable = dir.filePath("portable");
    const auto portableData = dir.filePath("portable/data");
    const auto unrelated = dir.filePath("unrelated");
    const auto managed = dir.filePath("managed/data");
    if (homeFallback != dir.filePath("home/.full_cycle_app/data")) return 21;
    if (discover({}, standard, {}, unrelated) != QStringList{standard}) return 22;
    if (discover(explicitData, standard, legacy, portable)
        != QStringList{explicitData, standard, legacy, portableData}) return 23;
    if (discover(standard + "/.", standard, {}, unrelated) != QStringList{standard}) return 24;
    if (!discover(managed, dir.filePath("missing/data"), {}, unrelated).isEmpty()) return 25;
    if (discover({}, dir.filePath("missing/data"), {}, portable) != QStringList{portableData}) return 26;
    if (!discover("relative/data", {}, {}, unrelated).isEmpty()) return 27;
    qInfo("PASS legacy discovery: standard profile, explicit overrides, portable marker, deduplication and no sibling scan");
    return 0;
}
