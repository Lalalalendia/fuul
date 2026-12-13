#include "window.h"
#include <QDir>
#include <QFile>
#include <QFileInfo>
#include <QJsonDocument>
#include <utility>

bool Window::configureTranslation(const QString &executor) {
    if (fixtureMode_ || !collectionIdle() || !translator_.isEmpty()) return false;
    const QFileInfo program(executor),database(backend_.arguments().front());
    const auto root=database.dir();
    const auto canonical=program.canonicalFilePath();
    if (!program.isAbsolute() || !program.isFile() || canonical.isEmpty() ||
        canonical==backend_.program() || canonical==database.canonicalFilePath() ||
        canonical==collector_ || canonical==collectionWorker_ ||
        database.fileName()!="projects.sqlite3" || !root.dirName().startsWith("fuul-native-")) return false;
    const QFileInfo marker(root.filePath(".fuul-test-profile"));
    QFile lease(marker.absoluteFilePath());
    if (!marker.isFile() || marker.isSymLink() || !lease.open(QIODevice::ReadOnly) ||
        lease.read(32)!="disposable\n") return false;
    const QFileInfo replay(root.filePath(".fuul-translation-replay.json"));
    QFile file(replay.absoluteFilePath());
    if (!replay.isFile() || replay.isSymLink() || replay.size()>1024*1024 || !file.open(QIODevice::ReadOnly))
        return false;
    const auto document=QJsonDocument::fromJson(file.read(1024*1024+1));
    const auto chapter=document.object()["chapter_index"].toInteger();
    if (chapter<=0 || !document.isObject()) return false;
    translator_=canonical;
    replayChapter_=chapter;
    return true;
}

bool Window::translationAvailable(const QJsonObject &chapter) const {
    return !translator_.isEmpty() && collectionIdle() && loaded() && !fixtureMode_
        && chapter["chapter_index"].toInteger()==replayChapter_
        && chapter["project_source_id"].toInteger()>0 && chapter["parse_status"]=="saved"
        && chapter["working_text_len"].toInteger()>0 && chapter["translated_text_len"].toInteger()==0
        && chapter["publish_status"].toString().isEmpty();
}

bool Window::startTranslation(const QJsonObject &chapter,qint64 account,qint64 project,
                               std::function<void(bool,bool)> done) {
    if (!translationAvailable(chapter) || account<=0 || project<=0 || !done) return false;
    const auto owners=accounts_->selectionModel()->selectedRows(0);
    if (owners.size()!=1 || owners.front().data(Qt::UserRole).toLongLong()!=account) return false;
    const auto index=chapter["chapter_index"].toInteger();
    const QStringList args{"--disposable-translation-events",
        QFileInfo(backend_.arguments().front()).dir().absolutePath(),QString::number(account),
        QString::number(project),QString::number(chapter["project_source_id"].toInteger()),QString::number(index)};
    return startOwnedJob(translator_,args,1,index,std::move(done));
}
