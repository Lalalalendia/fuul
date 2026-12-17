//! Reviewed local Erolate actions. No browser or network calls.
#include "erolate_workspace.h"
#include <QFile>
#include <QFileDialog>
#include <QFileInfo>
#include <QStringList>
#include <QInputDialog>
#include <QJsonDocument>
#include <QLabel>
#include <QLineEdit>
#include <QMessageBox>
#include <QPushButton>

namespace {
const auto localConsent="SAVE_LOCAL_EROLATE_STATE";
bool confirm(QWidget *parent,const QString &title,const QString &message) {
    QMessageBox box(QMessageBox::Question,title,message,QMessageBox::Yes|QMessageBox::No,parent);
    box.setTextFormat(Qt::PlainText);
    box.setDefaultButton(QMessageBox::No);
    return box.exec()==QMessageBox::Yes;
}
}

bool ErolateWorkspace::mutate(const QJsonObject &request,const QString &expected) {
    const auto chosen=link();
    const auto result=call(request,true);
    const bool ok=result["status"]==expected;
    if (!closing_ && !uncertain_) {
        reload(chosen);
        if (snapshot_["state"]=="ready" && snapshot_["account"].toInteger()==owner_)
            status_->setText(ok?"Локальное изменение сохранено и перечитано."
                :"Изменение не подтверждено; показано текущее состояние базы.");
        else status_->setText("Текущее состояние не удалось перечитать. Не повторяйте запись до проверки.");
    }
    return ok;
}

void ErolateWorkspace::initialize() {
    if (!initialize_->isEnabled() || !confirm(this,"Подготовка Erolate",
        "Подготовить существующую базу? Ранее сохранённые привязки и журнал не будут удалены.")) return;
    mutate({{"action","initialize"},{"consent","INITIALIZE_EROLATE_LEDGER"}},"READY");
}

void ErolateWorkspace::addLink() {
    if (!add_->isEnabled()) return;
    bool ok=false;
    const auto text=QInputDialog::getText(this,"Привязка Erolate","Числовой ID пользователя Erolate:",
        QLineEdit::Normal,QString(),&ok);
    if (!ok) return;
    const auto user=text.trimmed().toLongLong(&ok);
    if (!ok || user<=0) return;
    const auto login=QInputDialog::getText(this,"Привязка Erolate","Локальное имя аккаунта:",
        QLineEdit::Normal,QString(),&ok).trimmed();
    if (!ok || login.size()>256) return;
    if (!confirm(this,"Сохранить привязку",QString("Связать выбранный аккаунт Rulate с Erolate ID %1? Вход на сайт не выполняется.").arg(user))) return;
    const auto result=call({{"action","add_link"},{"user_id",user},{"login",login},{"consent",localConsent}},true);
    if (!closing_ && !uncertain_) {
        reload(result["link"].toInteger());
        if (result["status"]!="LINK_ADDED") status_->setText("Привязка не подтверждена.");
    }
}

void ErolateWorkspace::importCatalog() {
    if (!import_->isEnabled()) return;
    const auto path=QFileDialog::getOpenFileName(this,"Полный локальный снимок каталога",QString(),"JSON (*.json)");
    if (path.isEmpty()) return;
    const QFileInfo info(path);
    QFile file(path);
    if (!info.isFile() || info.isSymLink() || info.size()<=0 || info.size()>65536 || !file.open(QIODevice::ReadOnly)) {
        status_->setText("Требуется обычный JSON-файл не более 64 КиБ.");
        return;
    }
    QJsonParseError error;
    const auto doc=QJsonDocument::fromJson(file.read(65537),&error);
    const auto books=doc.array();
    if (error.error!=QJsonParseError::NoError || !doc.isArray() || books.isEmpty()) {
        status_->setText("Ожидается непустой массив объектов {book_id, title}.");
        return;
    }
    if (!confirm(this,"Импорт локального снимка",QString("Записей: %1. Книги вне полного снимка станут неактивными. "
        "Существующие исключения, пары и журнал сохраняются. Это не синхронизация с сайтом.").arg(books.size()))) return;
    mutate({{"action","import_catalog"},{"link",link()},{"books",books},
        {"expected",snapshot_["selected"].toObject()["catalog_revision"]},
        {"consent","IMPORT_REVIEWED_EROLATE_CATALOG"}},"LOCAL_CATALOG_IMPORTED");
}

void ErolateWorkspace::exclude() {
    if (!exclude_->isEnabled()) return;
    const auto book=selectedBook();
    const bool before=book["excluded"]==1;
    if (!confirm(this,"Исключение Erolate",
        (before?QString("Вернуть в подбор: "):QString("Исключить из подбора: "))+book["title"].toString())) return;
    mutate({{"action","exclude"},{"link",link()},{"book",book["book_id"]},
        {"expected",before},{"excluded",!before},{"consent",localConsent}},"EXCLUSION_SAVED");
}

void ErolateWorkspace::matchBook(bool remove) {
    if (!(remove?unmatch_:match_)->isEnabled()) return;
    const auto project=selectedProject(),book=selectedBook();
    const auto prior=selectedMatch(project["id"].toInteger());
    const auto expected=prior.isEmpty()?QJsonValue(QJsonValue::Null):prior["book_id"];
    const auto message=remove?QString("Удалить локальную связь для %1?").arg(project["title_ru"].toString()):
        QString("Связать «%1» с «%2»?").arg(project["title_ru"].toString(),book["title"].toString());
    if (!confirm(this,"Сопоставление",message+" История размещений сохранится.")) return;
    QJsonObject req{{"action",remove?"unmatch":"match"},{"link",link()},{"project",project["id"]},
        {"expected",expected},{"consent",localConsent}};
    if (!remove) req["book"]=book["book_id"];
    mutate(req,"MATCH_SAVED");
}

void ErolateWorkspace::autoMatch() {
    if (!auto_->isEnabled()) return;
    const auto chosen=link();
    const auto plan=call({{"action","auto_preview"},{"link",chosen}});
    if (closing_ || plan["status"]!="REVIEWED" || plan["link"].toInteger()!=chosen
        || !plan["candidates"].isArray() || plan["fingerprint"].toString().size()!=64) return;
    const auto pairs=plan["candidates"].toArray();
    if (pairs.isEmpty()) {
        status_->setText("Новых однозначных совпадений нет.");
        return;
    }
    QStringList details;
    for (const auto &value:pairs) {
        const auto pair=value.toObject();
        QString localTitle,remoteTitle;
        for (const auto &row:snapshot_["projects"].toArray())
            if (row.toObject()["id"]==pair["project_id"]) localTitle=row.toObject()["title_ru"].toString();
        for (const auto &row:snapshot_["selected"].toObject()["books"].toArray())
            if (row.toObject()["book_id"]==pair["erolate_book_id"]) remoteTitle=row.toObject()["title"].toString();
        if (localTitle.isEmpty() || remoteTitle.isEmpty()) {
            status_->setText("Каталог изменился. Перечитайте локальные данные перед подтверждением.");
            return;
        }
        details<<QString("Rulate #%1 «%2» → Erolate #%3 «%4» (%5%)")
            .arg(pair["project_id"].toInteger()).arg(localTitle)
            .arg(pair["erolate_book_id"].toInteger()).arg(remoteTitle)
            .arg(pair["confidence"].toDouble()*100.0,0,'f',1);
    }
    QMessageBox box(QMessageBox::Question,"Автосопоставление",
        QString("Сохранить %1 проверенных пар? Неоднозначные и существующие связи не меняются.").arg(pairs.size()),
        QMessageBox::Yes|QMessageBox::No,this);
    box.setTextFormat(Qt::PlainText);
    box.setDetailedText(details.join('\n'));
    box.setDefaultButton(QMessageBox::No);
    if (box.exec()!=QMessageBox::Yes) return;
    mutate({{"action","auto_save"},{"link",chosen},{"expected",plan["fingerprint"]},
        {"consent","SAVE_REVIEWED_EROLATE_AUTO_MATCHES"}},"AUTO_MATCH_SAVED");
}
