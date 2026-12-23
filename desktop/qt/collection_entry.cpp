#include "window.h"
#include "collection_dialog.h"
#include <QCloseEvent>
#include <QDir>
#include <QFile>
#include <QFileInfo>
#include <QRegularExpression>
#include <QSet>
#include <utility>

namespace {
QString layoutName(const QJsonObject &source) {
    const auto domain=source["domain"].toString();
    for (const auto &name:QStringList{"69shuba","101kanshu","101kks"})
        if (domain==name+".com") return name;
    return {};
}
}

bool Window::configureCollection(const QString &collector,const QString &worker,const QString &origin) {
    if (fixtureMode_ || collectionActive_ || !collector_.isEmpty()) return false;
    const QFileInfo program(collector), browser(worker), database(backend_.arguments().front());
    const QDir root=database.dir();
    static const QRegularExpression local("^http://127\\.0\\.0\\.1:([1-9][0-9]{0,4})$");
    const auto match=local.match(origin);
    if (!program.isAbsolute() || !program.isFile() || !browser.isAbsolute() || !browser.isFile() ||
        program.canonicalFilePath()==browser.canonicalFilePath() ||
        program.canonicalFilePath()==database.canonicalFilePath() ||
        browser.canonicalFilePath()==database.canonicalFilePath() ||
        program.canonicalFilePath()==backend_.program() || browser.canonicalFilePath()==backend_.program() ||
        !match.hasMatch() || match.captured(1).toInt()>65535 || database.fileName()!="projects.sqlite3" ||
        !root.dirName().startsWith("fuul-native-")) return false;
    const QFileInfo marker(root.filePath(".fuul-test-profile"));
    QFile file(marker.absoluteFilePath());
    if (!marker.isFile() || marker.isSymLink() || !file.open(QIODevice::ReadOnly) ||
        file.read(32)!="disposable\n") return false;
    collector_=program.canonicalFilePath();
    collectionWorker_=browser.canonicalFilePath();
    collectionOrigin_=origin;
    return !collector_.isEmpty() && !collectionWorker_.isEmpty();
}

bool Window::collectionAvailable(const QJsonObject &source) const {
    const auto name=layoutName(source);
    const auto count=source["toc_count"].toInteger();
    return !collector_.isEmpty() && collectionIdle() && loaded() && !fixtureMode_ && !name.isEmpty()
        && source["id"].toInteger()>0 && count>=1 && count<=9
        && source["source_url"].toString()==collectionOrigin_+"/source/"+name;
}

bool Window::startCollection(const QJsonObject &source,qint64 account,qint64 project,
                             const QList<qint64> &indexes,std::function<void(bool,bool)> done) {
    if (!collectionAvailable(source) || !done || source["project_id"].toInteger()!=project ||
        project<=0 || account<=0 || indexes.isEmpty() || indexes.size()>9) return false;
    const auto owners=accounts_->selectionModel()->selectedRows(0);
    if (owners.size()!=1 || owners.front().data(Qt::UserRole).toLongLong()!=account) return false;
    QStringList args{"--disposable-collection-events",
        QFileInfo(backend_.arguments().front()).dir().absolutePath(),collectionWorker_,collectionOrigin_,
        QString::number(account),QString::number(project),QString::number(source["id"].toInteger()),
        layoutName(source)};
    QSet<qint64> unique;
    for (const auto index:indexes) {
        if (index<=0 || index>source["toc_count"].toInteger() || unique.contains(index)) return false;
        unique.insert(index);
        args<<QString::number(index);
    }
    return startOwnedJob(collector_,args,static_cast<int>(indexes.size()),0,std::move(done));
}

bool Window::startOwnedJob(const QString &program,const QStringList &args,int total,qint64 chapter,
                           std::function<void(bool,bool)> done,const QByteArray &initialInput,TaskObserver observer) {
    if (!collectionIdle() || !done || program.isEmpty() || total<=0 || initialInput.size()>256*1024) return false;
    auto *job=new CollectionDialog(program,args,total,this,chapter,initialInput);
    job->setTaskObserver(std::move(observer));
    collectionJob_=job;
    collectionActive_=true;
    job->setAttribute(Qt::WA_DeleteOnClose);
    connect(job,&QDialog::finished,this,[this,job,done=std::move(done)](int){
        const bool confirmed=job->confirmed(), cancelled=job->cancelled();
        collectionActive_=false;
        collectionUncertain_=!confirmed;
        collectionJob_.clear();
        done(confirmed,cancelled);
    });
    job->open();
    job->start();
    return true;
}

void Window::continueManagedDrain() {
    if (drainScheduled_) return;
    drainScheduled_=true;
    QTimer::singleShot(100,this,[this]{
        drainScheduled_=false;
        if (draining_) close();
    });
}

void Window::closeEvent(QCloseEvent *event) {
    if (managedProfile_) {
        draining_=true;
        fixtureWritable_=false;
        monitorTimer_.stop();
        if (monitorWorker_.state()!=QProcess::NotRunning) monitorWorker_.closeWriteChannel();
        if (collectionActive_ || sourceEditDone_ || pinPending_ || !registryOperation_.isEmpty()) {
            if (collectionJob_) collectionJob_->reject();
            event->ignore();
            continueManagedDrain();
            return;
        }
        if (backend_.state()!=QProcess::NotRunning) {
            if (!readerClosing_) {
                readerClosing_=true;
                poll_.stop();
                backend_.closeWriteChannel();
            }
            event->ignore();
            continueManagedDrain();
            return;
        }
        QMainWindow::closeEvent(event);
        return;
    }
    if (collectionActive_) {
        if (collectionJob_) collectionJob_->reject();
        event->ignore();
        return;
    }
    QMainWindow::closeEvent(event);
}
