//! Save exactly the separately approved manifest; never replace retained live evidence.
#include "window.h"
#include "workspace_legacy_profile.h"
#include "batch_dialog.h"
#include <QCryptographicHash>
#include <QDir>
#include <QFile>
#include <QFileInfo>
#include <QJsonDocument>
#include <QMessageBox>

bool Window::startApprovedBatch(const QByteArray &approved,qint64 account,qint64 project,qint64 source) {
    if (!liveBatchPilot_ || !batchMode() || !collectionIdle() || !loaded() || fixtureMode_
        || approved.isEmpty() || approved.size()>1024*1024) return false;
    const auto owners=accounts_->selectionModel()->selectedRows(0);
    if (owners.size()!=1 || owners.front().data(Qt::UserRole).toLongLong()!=account) return false;
    const auto manifest=QJsonDocument::fromJson(approved).object();
    const auto chapters=manifest["chapters"].toArray();
    const auto waves=manifest["reviewed_waves"].toArray();
    const auto workers=manifest["workers"].toInteger();
    if (manifest["consent"]!="SEND_SELECTED_BATCH_TO_GEMINI_ONCE"
        || manifest["account"].toInteger()!=account || manifest["project"].toInteger()!=project
        || manifest["source"].toInteger()!=source || chapters.isEmpty() || chapters.size()>32
        || waves.isEmpty() || workers<1 || workers>8) return false;
    const QDir root=QFileInfo(backend_.arguments().front()).dir();
    if (!isLiveWorkspace(root.absolutePath())) {
        const QFileInfo marker(root.filePath(".fuul-test-profile"));
        QFile lease(marker.absoluteFilePath());
        if (!root.dirName().startsWith("fuul-native-") || !marker.isFile() || marker.isSymLink()
            || !lease.open(QIODevice::ReadOnly) || lease.read(32)!="disposable\n") return false;
    } else if (!managedProfile_) return false;
    const QFileInfo path(root.filePath(".fuul-translation-live-batch.json"));
    QFile file(path.absoluteFilePath());
    if (path.exists() || path.isSymLink() || !file.open(QIODevice::WriteOnly|QIODevice::NewOnly)) {
        QMessageBox::warning(this,"Gemini","Сохранённое задание уже существует или недоступно. Повтор запрещён.");
        return false;
    }
    if (file.write(approved)!=approved.size() || !file.flush()) {
        file.close();
        collectionUncertain_=true;
        QMessageBox::warning(this,"Gemini","HOLD: не удалось сохранить утверждённое задание.");
        return true;
    }
    file.close();
    const auto sha=QString::fromLatin1(QCryptographicHash::hash(approved,QCryptographicHash::Sha256).toHex());
    const QStringList args{"--disposable-live-batch-events",root.absolutePath(),QString::number(account),
        QString::number(project),QString::number(source),sha};
    BatchDialog job(batchExecutor_,args,chapters,static_cast<int>(workers),false,this,waves);
    job.setTaskObserver(translationTaskObserver(account,project,source));
    collectionJob_=&job;
    collectionActive_=true;
    job.start();
    job.exec();
    collectionActive_=false;
    collectionUncertain_=!job.confirmed() || job.terminalStatus()=="BATCH_HELD";
    collectionJob_.clear();
    return true;
}
