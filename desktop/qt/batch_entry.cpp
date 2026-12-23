#include "window.h"
#include "workspace_legacy_profile.h"
#include "batch_dialog.h"
#include "project_card.h"
#include "card_quality.h"
#include <QCryptographicHash>
#include <QDir>
#include <QFile>
#include <QFileInfo>
#include <QJsonDocument>
#include <QRegularExpression>
#include <algorithm>
#include <utility>

namespace {
QByteArray readManifest(const QDir &root) {
    const QFileInfo info(root.filePath(".fuul-translation-batch.json"));
    QFile file(info.absoluteFilePath());
    if (!info.isFile() || info.isSymLink() || info.size()>4*1024*1024
        || !file.open(QIODevice::ReadOnly)) return {};
    const auto bytes=file.read(4*1024*1024+1);
    return bytes.size()<=4*1024*1024?bytes:QByteArray{};
}

QString digest(const QByteArray &bytes) {
    return QString::fromLatin1(QCryptographicHash::hash(bytes,QCryptographicHash::Sha256).toHex());
}

bool validManifest(const QJsonObject &manifest) {
    const auto workers=manifest.value("workers").toInteger(1);
    const auto chapters=manifest.value("chapters").toArray();
    if (workers<1 || workers>8 || chapters.isEmpty() || chapters.size()>32
        || manifest["account"].toInteger()<=0 || manifest["project"].toInteger()<=0
        || manifest["source"].toInteger()<=0) return false;
    const QRegularExpression hash("^[0-9a-f]{64}$");
    qint64 previous=0;
    for (const auto &value:chapters) {
        const auto row=value.toObject();
        const auto chapter=row["chapter_index"].toInteger();
        if (chapter<=previous || !hash.match(row["source_hash"].toString()).hasMatch()
            || !hash.match(row["xhtml_sha256"].toString()).hasMatch()) return false;
        previous=chapter;
    }
    return true;
}
}

bool Window::configureBatch(const QString &executor,bool live) {
    if (fixtureMode_ || !collectionIdle() || batchMode() || !translator_.isEmpty()
        || (!managedProfile_ && !collector_.isEmpty()))
        return false;
    const QFileInfo program(executor),database(backend_.arguments().front());
    const auto root=database.dir();
    const auto canonical=program.canonicalFilePath();
    if (!program.isAbsolute() || !program.isFile() || canonical.isEmpty() || canonical==backend_.program()
        || canonical==database.canonicalFilePath() || database.fileName()!="projects.sqlite3") return false;
    if (isLiveWorkspace(root.absolutePath())) {
        if (!managedProfile_ || !live) return false;
    } else {
        const QFileInfo marker(root.filePath(".fuul-test-profile"));
        QFile lease(marker.absoluteFilePath());
        if (!root.dirName().startsWith("fuul-native-") || !marker.isFile() || marker.isSymLink()
            || !lease.open(QIODevice::ReadOnly) || lease.read(32)!="disposable\n") return false;
    }
    if (!live) {
        const auto bytes=readManifest(root);
        const auto manifest=QJsonDocument::fromJson(bytes).object();
        if (!validManifest(manifest)) return false;
        batchManifest_=manifest;
        batchHash_=digest(bytes);
    }
    liveBatchPilot_=live;
    batchExecutor_=canonical;
    return true;
}

bool Window::batchAvailable(const QJsonArray &chapters,qint64 account,qint64 project,qint64 source) const {
    if (!batchMode() || liveBatchPilot_ || !collectionIdle() || !loaded() || fixtureMode_
        || batchManifest_["account"].toInteger()!=account || batchManifest_["project"].toInteger()!=project
        || batchManifest_["source"].toInteger()!=source) return false;
    const auto planned=batchManifest_["chapters"].toArray();
    if (chapters.size()!=planned.size()) return false;
    const QDir root=QFileInfo(backend_.arguments().front()).dir();
    const bool resume=QFileInfo::exists(root.filePath(".fuul-batch-"+batchHash_));
    bool pending=false;
    for (qsizetype i=0;i<chapters.size();++i) {
        const auto row=chapters[i].toObject();
        if (row["chapter_index"]!=planned[i].toObject()["chapter_index"]
            || row["project_source_id"].toInteger()!=source || row["parse_status"]!="saved"
            || row["working_text_len"].toInteger()<=0 || !row["publish_status"].toString().isEmpty())
            return false;
        const bool translated=row["translated_text_len"].toInteger()>0;
        if (translated && (!resume || pending)) return false;
        pending=pending || !translated;
    }
    return true;
}

bool Window::startBatch(const QJsonArray &chapters,qint64 account,qint64 project,qint64 source,
                        std::function<void(bool,bool)> done) {
    if (!done || !batchAvailable(chapters,account,project,source)) return false;
    const auto owners=accounts_->selectionModel()->selectedRows(0);
    if (owners.size()!=1 || owners.front().data(Qt::UserRole).toLongLong()!=account) return false;
    const QDir root=QFileInfo(backend_.arguments().front()).dir();
    if (digest(readManifest(root))!=batchHash_) return false;
    const bool resume=QFileInfo::exists(root.filePath(".fuul-batch-"+batchHash_));
    const QStringList args{resume?"--disposable-batch-resume":"--disposable-batch-replay",
        root.absolutePath(),QString::number(account),QString::number(project),QString::number(source),batchHash_};
    auto *job=new BatchDialog(batchExecutor_,args,batchManifest_["chapters"].toArray(),
        static_cast<int>(batchManifest_.value("workers").toInteger(1)),resume,this);
    job->setTaskObserver(translationTaskObserver(account,project,source));
    collectionJob_=job;
    collectionActive_=true;
    job->setAttribute(Qt::WA_DeleteOnClose);
    connect(job,&QDialog::finished,this,[this,job,done=std::move(done)](int){
        const bool confirmed=job->confirmed(),cancelled=job->cancelled();
        collectionActive_=false;
        collectionUncertain_=!confirmed;
        collectionJob_.clear();
        done(confirmed,cancelled);
    });
    job->open();
    job->start();
    return true;
}

QJsonArray ProjectCard::selectedBatchRows() const {
    auto indexes=toc_->selectionModel()->selectedRows(0);
    std::sort(indexes.begin(),indexes.end(),[](const auto &a,const auto &b){return a.row()<b.row();});
    QJsonArray selected;
    for (const auto &index:indexes) {
        if (index.row()<0 || index.row()>=chapterRows_.size()) return {};
        selected.append(chapterRows_[index.row()]);
    }
    return selected;
}

void ProjectCard::translateBatchSelected(Window &window) {
    const auto source=selectedSource();
    const auto chapters=selectedBatchRows();
    if (!window.batchAvailable(chapters,account_,project_,source)) return;
    const auto finish=[self=QPointer<ProjectCard>(this),source](bool confirmed,bool cancelled) {
        if (!self) return;
        self->controlPending_=false;
        self->setEnabled(true);
        if (!confirmed) {
            self->status_->setText("HOLD: результат пакета не подтверждён");
            self->updateControls();
            return;
        }
        if (cancelled) self->status_->setText("Пакет остановлен; сохранённые главы не будут переведены повторно");
        self->qualityPages_->invalidate();
        self->refreshSource_=source;
        self->loaded_=false;
        self->sourceLoaded_=false;
        self->updateControls();
        self->request();
    };
    controlPending_=true;
    updateControls();
    setEnabled(false);
    if (!window.startBatch(chapters,account_,project_,source,finish)) finish(false,false);
}
