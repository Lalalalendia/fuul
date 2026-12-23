#include "window.h"
#include "live_translation_settings.h"
#include <QDir>
#include <QFile>
#include <QFileInfo>
#include <QJsonDocument>
#include <QJsonArray>
#include <QCryptographicHash>
#include <QMessageBox>
#include <QRegularExpression>
#include <utility>

namespace {
QJsonObject keyReview(const QString &program,const QString &root,qint64 account,
                     qint64 project,qint64 source,qint64 chapter,const QString &digest) {
    QProcess reader;
    reader.start(program,{"--disposable-live-key-review",root,QString::number(account),
        QString::number(project),QString::number(source),QString::number(chapter),digest});
    if (!reader.waitForStarted(2000) || !reader.waitForFinished(8000)) {
        reader.kill();
        reader.waitForFinished(2000);
        return {};
    }
    if (reader.exitStatus()!=QProcess::NormalExit || reader.exitCode()!=0) return {};
    const auto bytes=reader.readAllStandardOutput();
    if (bytes.size()>512*1024) return {};
    const auto result=QJsonDocument::fromJson(bytes).object();
    if (result["status"]!="LOCAL_KEY_REVIEW" || result["production_authority"]!=QJsonValue(false))
        return {};
    return result;
}
}

bool Window::configureTranslation(const QString &executor,bool live) {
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
    const QFileInfo plan(root.filePath(live?".fuul-translation-live.json":".fuul-translation-replay.json"));
    QFile file(plan.absoluteFilePath());
    if (!plan.isFile() || plan.isSymLink() || plan.size()>1024*1024 || !file.open(QIODevice::ReadOnly))
        return false;
    const auto bytes=file.read(1024*1024+1);
    if (bytes.size()>1024*1024) return false;
    const auto document=QJsonDocument::fromJson(bytes);
    if (!document.isObject()) return false;
    const auto data=document.object();
    const auto chapter=data[live?"chapter":"chapter_index"].toInteger();
    if (chapter<=0) return false;
    if (live) {
        const QRegularExpression digest("^[0-9a-f]{64}$");
        if (data["consent"]!="SEND_SELECTED_CHAPTER_TO_GEMINI_ONCE"
            || data["account"].toInteger()<=0 || data["project"].toInteger()<=0
            || data["source"].toInteger()<=0 || data["model_id"].toString().isEmpty()
            || !digest.match(data["key_sha256"].toString()).hasMatch()
            || !digest.match(data["source_hash"].toString()).hasMatch()
            || !digest.match(data["xhtml_sha256"].toString()).hasMatch()) return false;
        livePlan_=data;
        liveReviewHash_=QString::fromLatin1(QCryptographicHash::hash(bytes,QCryptographicHash::Sha256).toHex());
    }
    translator_=canonical;
    replayChapter_=chapter;
    return true;
}

bool Window::translationAvailable(const QJsonObject &chapter,qint64 account,qint64 project) const {
    const bool scope=livePlan_.isEmpty() || (livePlan_["account"].toInteger()==account
        && livePlan_["project"].toInteger()==project
        && livePlan_["source"].toInteger()==chapter["project_source_id"].toInteger());
    return scope && !translator_.isEmpty() && collectionIdle() && loaded() && !fixtureMode_
        && chapter["chapter_index"].toInteger()==replayChapter_
        && chapter["project_source_id"].toInteger()>0 && chapter["parse_status"]=="saved"
        && chapter["working_text_len"].toInteger()>0 && chapter["translated_text_len"].toInteger()==0
        && chapter["publish_status"].toString().isEmpty();
}

bool Window::approveTranslation(const QJsonObject &chapter,qint64 account,qint64 project,QWidget *parent) {
    liveApproved_=false;
    liveDraft_.clear();
    if (!translationAvailable(chapter,account,project)) return false;
    if (livePlan_.isEmpty()) return true;
    auto options=livePlan_;
    const auto local=keyReview(translator_,QFileInfo(backend_.arguments().front()).dir().absolutePath(),
        account,project,livePlan_["source"].toInteger(),replayChapter_,liveReviewHash_);
    const auto keys=local["keys"].toArray();
    const auto glossary=local["glossary"].toObject();
    const auto revision=glossary["revision"].toString();
    if (keys.isEmpty() || !QRegularExpression("^[0-9a-f]{64}$").match(revision).hasMatch()) {
        QMessageBox::warning(parent,"Gemini","Не удалось проверить сохранённые ключи, квоты или глоссарий.");
        return false;
    }
    options["key_review"]=keys;
    QJsonObject draft;
    if (!editLiveTranslationSettings(options,draft,parent)) return false;
    draft["glossary_sha256"]=revision;
    const auto key=draft["key_sha256"].toString().right(8);
    const auto request=QString::fromUtf8(QJsonDocument(draft["request"].toObject()).toJson(QJsonDocument::Compact));
    const auto summary=QString("Будет отправлена одна выбранная глава в Gemini. Возможен расход квоты.\n"
        "Испытательная копия профиля; повтор неопределённого запроса запрещён.\n\n"
        "Аккаунт: %1; проект: %2; источник: %3; глава: %4\n"
        "Модель: %5\nКлюч (суффикс SHA-256): %6\nНастройки: %7\nПрокси: %8\n"
        "Глоссарий проекта: %9 записей, %10 терминов с правилами версий\n"
        "Ревизия: %11\nТолько подходящий контекст главы.\n\nПодтвердить отправку?")
        .arg(account).arg(project).arg(livePlan_["source"].toInteger()).arg(replayChapter_)
        .arg(draft["model_id"].toString(),key,request)
        .arg(livePlan_["proxy"].toObject()["enabled"].toBool()?"включён":"выключен")
        .arg(glossary["terms"].toInteger()).arg(glossary["versioned_terms"].toInteger())
        .arg(revision.left(12));
    QMessageBox review(QMessageBox::Question,"Gemini — подтверждение испытания",summary,
                       QMessageBox::Yes|QMessageBox::No,parent);
    review.setTextFormat(Qt::PlainText);
    review.setDetailedText(draft["custom_prompt"].toString());
    review.setDefaultButton(QMessageBox::No);
    review.setEscapeButton(QMessageBox::No);
    liveApproved_=review.exec()==QMessageBox::Yes;
    if (liveApproved_) liveDraft_=QJsonDocument(draft).toJson(QJsonDocument::Compact);
    return liveApproved_;
}

bool Window::startTranslation(const QJsonObject &chapter,qint64 account,qint64 project,
                               std::function<void(bool,bool)> done) {
    const bool approved=std::exchange(liveApproved_,false);
    auto draft=std::exchange(liveDraft_,QByteArray{});
    const bool live=!livePlan_.isEmpty();
    if ((live && (!approved || draft.isEmpty())) || !translationAvailable(chapter,account,project)
        || account<=0 || project<=0 || !done)
        return false;
    const auto owners=accounts_->selectionModel()->selectedRows(0);
    if (owners.size()!=1 || owners.front().data(Qt::UserRole).toLongLong()!=account) return false;
    const auto index=chapter["chapter_index"].toInteger();
    QStringList args{live?"--disposable-live-draft-translation-events":"--disposable-translation-events",
        QFileInfo(backend_.arguments().front()).dir().absolutePath(),QString::number(account),
        QString::number(project),QString::number(chapter["project_source_id"].toInteger()),QString::number(index)};
    if (live) args<<liveReviewHash_<<QString::fromLatin1(
        QCryptographicHash::hash(draft,QCryptographicHash::Sha256).toHex());
    return startOwnedJob(translator_,args,1,index,std::move(done),draft,
        translationTaskObserver(account,project,chapter["project_source_id"].toInteger()));
}
