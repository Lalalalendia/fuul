//! Local-only recovery on the original disposable live manifest.
#include "window.h"
#include "batch_dialog.h"
#include "workspace_legacy_profile.h"
#include <QTemporaryDir>
#include "project_card.h"
#include "card_quality.h"
#include <QComboBox>
#include <QCryptographicHash>
#include <QRegularExpression>
#include <QDir>
#include <QFile>
#include <QFileInfo>
#include <QJsonDocument>
#include <QMessageBox>
#include <QPlainTextEdit>
#include <QVBoxLayout>

namespace {
struct Retained {
    QByteArray bytes;
    QJsonObject manifest;
    QString sha;
};

Retained readRetained(const QDir &root,qint64 account,qint64 project,qint64 source,bool managed) {
    // Managed live profiles and disposable fixtures have distinct markers.
    // The Rust worker still validates the full manifest, digest and write lease.
    const bool live=isLiveWorkspace(root.absolutePath());
    if (live && !managed) return {};
    if (!live) {
        const QFileInfo marker(root.filePath(".fuul-test-profile"));
        QFile lease(marker.absoluteFilePath());
        if (!root.dirName().startsWith("fuul-native-") || !marker.isFile() || marker.isSymLink()
            || !lease.open(QIODevice::ReadOnly) || lease.read(32)!="disposable\n") return {};
    }
    const QFileInfo path(root.filePath(".fuul-translation-live-batch.json"));
    QFile file(path.absoluteFilePath());
    if (!path.isFile() || path.isSymLink() || path.size()>1024*1024
        || !file.open(QIODevice::ReadOnly)) return {};
    const auto bytes=file.read(1024*1024+1);
    if (bytes.isEmpty() || bytes.size()>1024*1024) return {};
    const auto manifest=QJsonDocument::fromJson(bytes).object();
    const auto chapters=manifest["chapters"].toArray();
    if (manifest["consent"]!="SEND_SELECTED_BATCH_TO_GEMINI_ONCE"
        || manifest["account"].toInteger()!=account || manifest["project"].toInteger()!=project
        || manifest["source"].toInteger()<=0 || (source>0 && manifest["source"].toInteger()!=source)
        || chapters.isEmpty() || chapters.size()>32) return {};
    qint64 previous=0;
    for (const auto &row:chapters) {
        const auto id=row.toObject()["chapter_index"].toInteger();
        if (id<=previous) return {};
        previous=id;
    }
    return {bytes,manifest,QString::fromLatin1(QCryptographicHash::hash(bytes,QCryptographicHash::Sha256).toHex())};
}

QJsonObject review(const QString &program,const QStringList &args) {
    QProcess reader;
    reader.start(program,args);
    if (!reader.waitForStarted(2000)) return {};
    reader.closeWriteChannel();
    if (!reader.waitForFinished(20000)) {
        reader.kill(); reader.waitForFinished(2000); return {};
    }
    if (reader.exitStatus()!=QProcess::NormalExit || reader.exitCode()!=0) return {};
    const auto bytes=reader.readAllStandardOutput();
    if (bytes.size()>512*1024) return {};
    const auto result=QJsonDocument::fromJson(bytes).object();
    if (result["event"]!="finished" || result["job_kind"]!="translation_batch"
        || result["provider_starts"].toInteger(-1)!=0 || result["production_authority"]!=QJsonValue(false)
        || result["worker_closed"]!=QJsonValue(true)) return {};
    return result;
}

QJsonObject showReview(const QJsonObject &result,const QJsonArray &chapters,
                       const QJsonObject &manifest,QWidget *parent) {
    QJsonObject approval;
    QDialog dialog(parent);
    dialog.setObjectName("batch_repair_review");
    dialog.setWindowTitle("Недостающие фрагменты — локальная проверка");
    dialog.resize(640,480);
    auto *layout=new QVBoxLayout(&dialog);
    auto *text=new QPlainTextEdit;
    text->setObjectName("batch_repair_plan");
    text->setReadOnly(true);
    const auto done=result["done"].toInteger(-1);
    if (result["status"]=="LOCAL_REPAIR_REVIEW" && result["total"].toInteger(-1)==chapters.size()
        && done>=0 && done<chapters.size()
        && result["chapter_index"]==chapters[done].toObject()["chapter_index"]) {
        const auto plan=result["plan"].toObject();
        const auto strict=plan["strict_missing"].toObject();
        text->setPlainText(QString("Глава %1. Сохранено фрагментов: %2. Пропущено: %3.\n"
            "Запросы Gemini не выполнялись.\n%4\n\n")
            .arg(result["chapter_index"].toInteger()).arg(plan["retained_segments"].toInteger())
            .arg(plan["missing_atom_count"].toInteger())
            .arg(strict["status"]=="REVIEW_READY"?"Точное задание на пропуски готово к отдельному согласованию.":
                "HOLD: безопасное задание на доперевод не подтверждено.")
            +QString::fromUtf8(QJsonDocument(plan).toJson(QJsonDocument::Indented)));
        text->setProperty("strict_status",strict["status"].toString());
    } else {
        text->setPlainText("HOLD: нет подтверждённого плана восстановления для следующей главы.");
    }
    layout->addWidget(text);
    const auto plan=result["plan"].toObject();
    const auto strict=plan["strict_missing"].toObject();
    const QRegularExpression hash("^[0-9a-f]{64}$");
    if (text->property("strict_status").toString()=="REVIEW_READY"
        && plan["repair_attempt_exists"]==QJsonValue(false)
        && strict["estimated_requests"].toInteger(-1)==1
        && hash.match(strict["pack_sha256"].toString()).hasMatch()
        && hash.match(strict["coverage_sha256"].toString()).hasMatch()) {
        auto *keys=new QComboBox;
        keys->setObjectName("batch_repair_key");
        for (const auto &key:manifest["selected_keys"].toArray()) {
            const auto id=key.toString();
            if (hash.match(id).hasMatch()) keys->addItem("Ключ "+id.right(8),id);
        }
        layout->addWidget(keys);
        auto *send=new QPushButton("Утвердить один запрос доперевода");
        send->setObjectName("batch_repair_approve");
        send->setAutoDefault(false);
        send->setEnabled(keys->count()>0);
        layout->addWidget(send);
        QObject::connect(send,&QPushButton::clicked,&dialog,[&]{
            const auto key=keys->currentData().toString();
            if (!hash.match(key).hasMatch()) return;
            QMessageBox consent(QMessageBox::Warning,"Подтверждение доперевода",
                QString("Глава %1. Модель %2. Ключ %3.\n"
                    "Один запрос только для проверенных пропусков; расход квоты и возможная оплата. "
                    "Повтор не выполняется автоматически.\nSHA-256 пакета: %4")
                    .arg(result["chapter_index"].toInteger()).arg(manifest["model_id"].toString())
                    .arg(key.right(8),strict["pack_sha256"].toString()),
                QMessageBox::Yes|QMessageBox::No,&dialog);
            consent.setObjectName("batch_repair_consent");
            consent.setDefaultButton(QMessageBox::No);
            consent.setEscapeButton(QMessageBox::No);
            consent.setTextFormat(Qt::PlainText);
            if (consent.exec()!=QMessageBox::Yes) return;
            approval=QJsonObject{{"consent","SEND_REVIEWED_MISSING_ONCE"},{"key_sha256",key},
                {"pack_sha256",strict["pack_sha256"]},{"coverage_sha256",strict["coverage_sha256"]}};
            dialog.accept();
        });
    }
    auto *close=new QPushButton("Закрыть");
    close->setObjectName("batch_repair_review_close");
    layout->addWidget(close);
    QObject::connect(close,&QPushButton::clicked,&dialog,&QDialog::accept);
    dialog.exec();
    return approval;
}
}

bool Window::batchRecoveryAvailable(qint64 account,qint64 project,qint64 source) const {
    if (!liveBatchPilot_ || !batchMode() || collectionActive_ || !loaded() || fixtureMode_
        || account<=0 || project<=0 || source<=0) return false;
    const QDir root=QFileInfo(backend_.arguments().front()).dir();
    return !readRetained(root,account,project,source,managedProfile_).bytes.isEmpty();
}

bool Window::recoverBatch(qint64 account,qint64 project,qint64 source,QWidget *parent,
                          const QString &expectedSha) {
    if (!batchRecoveryAvailable(account,project,source)) return false;
    const auto owners=accounts_->selectionModel()->selectedRows(0);
    if (owners.size()!=1 || owners.front().data(Qt::UserRole).toLongLong()!=account) return false;
    const QDir root=QFileInfo(backend_.arguments().front()).dir();
    const auto retained=readRetained(root,account,project,source,managedProfile_);
    if (retained.bytes.isEmpty() || (!expectedSha.isEmpty() && retained.sha!=expectedSha)) return false;
    const QFileInfo journal(root.filePath(".fuul-batch-"+retained.sha));
    const bool hasJournal=journal.isDir() && !journal.isSymLink();
    QMessageBox menu(QMessageBox::Information,"Восстановление Gemini",
        "Локальный импорт, проверка пропусков и закрытие задания. Доперевод требует отдельного согласия и разрешения отправки.",
        QMessageBox::NoButton,parent);
    menu.setObjectName("batch_recovery_menu");
    auto *recover=menu.addButton("Импорт готовых ответов",QMessageBox::ActionRole);
    recover->setObjectName("batch_recover_completed");
    auto *inspect=menu.addButton("Проверить пропуски",QMessageBox::ActionRole);
    inspect->setObjectName("batch_recover_inspect");
    auto *repair=menu.addButton("Импорт сохранённого доперевода",QMessageBox::ActionRole);
    repair->setObjectName("batch_recover_import");
    recover->setEnabled(hasJournal);
    inspect->setEnabled(hasJournal);
    repair->setEnabled(hasJournal);
    auto *retire=menu.addButton("Закрыть задание и сохранить историю",QMessageBox::ActionRole);
    retire->setObjectName("batch_recover_retire");
    auto *cancel=menu.addButton(QMessageBox::Cancel);
    menu.setDefaultButton(cancel);
    menu.setEscapeButton(cancel);
    menu.exec();
    const auto *selected=menu.clickedButton();
    if (selected!=recover && selected!=inspect && selected!=repair && selected!=retire) return false;
    if (readRetained(root,account,project,source,managedProfile_).bytes!=retained.bytes || collectionActive_) return false;
    const QStringList scope{root.absolutePath(),QString::number(account),
        QString::number(project),QString::number(source),retained.sha};
    auto args=scope;
    const auto chapters=retained.manifest["chapters"].toArray();
    if (selected==retire) {
        args.prepend("--disposable-live-batch-retire");
        if (QMessageBox::question(parent,"Закрытие задания",
            "Сохранить историю и освободить очередь? Неимпортированные ответы и неопределённые запросы заблокируют закрытие.",
            QMessageBox::Yes|QMessageBox::No,QMessageBox::No)!=QMessageBox::Yes) return false;
        collectionActive_=true;
        const auto result=review(batchExecutor_,args);
        collectionActive_=false;
        const bool ok=result["status"]=="BATCH_RETIRED" && result["archived_sha256"]==retained.sha
            && result["total"].toInteger(-1)==chapters.size()
            && !QFileInfo::exists(root.filePath(".fuul-translation-live-batch.json"));
        if (ok) {
            collectionUncertain_=false; autoBatchRecoveryOnly_=false;
            TaskSnapshot snapshot;
            snapshot.kind="Перевод";
            snapshot.executor="Gemini Translator · локальное восстановление";
            snapshot.status="Задание закрыто; история сохранена";
            snapshot.network="Локальное закрытие · без запросов";
            const auto count=result["done"].toInteger(-1);
            if (count>=0 && count<=chapters.size()) snapshot.done=static_cast<int>(count);
            snapshot.total=static_cast<int>(chapters.size());
            snapshot.state=TaskState::Stopped;
            snapshot.rows=chapterTaskRows(chapters,snapshot.done,0,TaskState::Stopped);
            translationTaskObserver(account,project,source)(snapshot);
        }
        QMessageBox::information(parent,"Закрытие задания",ok?
            "История сохранена. Можно подготовить следующее задание.":
            "HOLD: закрытие не подтверждено; сохранённое задание остаётся.");
        return ok;
    }
    if (selected==inspect) {
        args.prepend("--disposable-live-batch-repair-review");
        collectionActive_=true;
        const auto result=review(batchExecutor_,args);
        collectionActive_=false;
        const auto approval=showReview(result,chapters,retained.manifest,parent);
        if (approval.isEmpty() || collectionActive_
            || readRetained(root,account,project,source,managedProfile_).bytes!=retained.bytes) return false;
        auto sendArgs=scope;
        sendArgs.prepend("--disposable-live-batch-repair-events");
        const auto prefix=static_cast<int>(result["done"].toInteger(-1));
        if (prefix<0 || prefix>=chapters.size()) return false;
        const bool priorUncertain=collectionUncertain_;
        BatchDialog job(batchExecutor_,sendArgs,chapters,1,false,this,{},false,approval,prefix);
        job.setTaskObserver(translationTaskObserver(account,project,source));
        collectionJob_=&job;
        collectionActive_=true;
        job.start();
        job.exec();
        collectionActive_=false;
        collectionUncertain_=priorUncertain || !job.confirmed();
        collectionJob_.clear();
        return true;
    }
    args.prepend(selected==repair?"--disposable-live-batch-repair-import":"--disposable-live-batch-recover");
    const bool priorUncertain=collectionUncertain_;
    BatchDialog job(batchExecutor_,args,chapters,1,true,this,{},true);
    job.setTaskObserver(translationTaskObserver(account,project,source));
    collectionJob_=&job;
    collectionActive_=true;
    job.start();
    job.exec();
    collectionActive_=false;
    collectionUncertain_=!job.confirmed() || job.terminalStatus()=="BATCH_HELD"
        || (priorUncertain && job.terminalStatus()!="BATCH_COMPLETED");
    if (!collectionUncertain_) autoBatchRecoveryOnly_=false;
    collectionJob_.clear();
    return true;
}

void ProjectCard::recoverBatchSelected() {
    auto *window=dynamic_cast<Window*>(parentWidget());
    if (!window || !batchRecovery_->isEnabled()) return;
    const auto source=selectedSource();
    if (!window->recoverBatch(account_,project_,source,this)) return;
    if (!window->collectionIdle())
        status_->setText("HOLD: требуется проверка сохранённых результатов; новые запросы заблокированы");
    qualityPages_->invalidate();
    refreshSource_=source;
    loaded_=false;
    sourceLoaded_=false;
    updateControls();
    request();
}

TaskSnapshot Window::retainedTranslationTask(qint64 account,qint64 project) const {
    if (!liveBatchPilot_ || !batchMode() || fixtureMode_ || account<=0 || project<=0
        || backend_.arguments().isEmpty()) return {};
    const QDir root=QFileInfo(backend_.arguments().front()).dir();
    const auto retained=readRetained(root,account,project,0,managedProfile_);
    if (retained.bytes.isEmpty()) return {};
    const auto chapters=retained.manifest["chapters"].toArray();
    TaskSnapshot snapshot;
    snapshot.kind="Перевод";
    snapshot.executor="Gemini Translator · сохранённое задание";
    snapshot.status="Найден сохранённый план; прогресс не проверен. Откройте «Восстановление Gemini».";
    snapshot.network="Не проверялась · запросы не выполняются";
    snapshot.source=retained.manifest["source"].toInteger();
    snapshot.total=static_cast<int>(chapters.size());
    snapshot.state=TaskState::Held;
    snapshot.rows=chapterTaskRows(chapters,-1,0,TaskState::Held);
    return snapshot;
}

bool runRetainedTaskScopeTest() {
    QTemporaryDir temp;
    if (!temp.isValid()) return false;
    const QDir root(temp.path());
    const auto write=[&](const QString &name,const QByteArray &bytes) {
        QFile file(root.filePath(name));
        return file.open(QIODevice::WriteOnly|QIODevice::NewOnly) && file.write(bytes)==bytes.size() && file.flush();
    };
    const QJsonObject manifest{{"consent","SEND_SELECTED_BATCH_TO_GEMINI_ONCE"},{"account",2},{"project",3},
        {"source",4},{"chapters",QJsonArray{QJsonObject{{"chapter_index",7}},QJsonObject{{"chapter_index",8}}}}};
    const auto bytes=QJsonDocument(manifest).toJson(QJsonDocument::Compact);
    if (!write(".fuul-live-profile","FUUL live profile v1\n") || !write(".fuul-translation-live-batch.json",bytes)) return false;
    return readRetained(root,2,3,4,true).bytes==bytes
        && readRetained(root,2,3,0,true).bytes==bytes
        && readRetained(root,2,3,4,false).bytes.isEmpty()
        && readRetained(root,1,3,4,true).bytes.isEmpty()
        && readRetained(root,2,9,4,true).bytes.isEmpty()
        && readRetained(root,2,3,5,true).bytes.isEmpty();
}
