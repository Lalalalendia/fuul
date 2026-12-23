#include "project_card.h"
#include "chapter_dialog.h"
#include "translation_dialog.h"
#include "card_quality.h"
#include "card_log.h"
#include "window.h"
#include <QMessageBox>
#include <algorithm>

void ProjectCard::openRulateChapter(int row,int column) {
    if (!loaded_ || failed_ || column!=3 || row<0 || row>=rulateRows_.size()) return;
    const auto chapter=rulateRows_[row].toObject();
    const auto id=chapter["rulate_chapter_id"].toInteger();
    if (id<=0) return;
    if (chapter["text_len"].toInteger()<=0) {
        QMessageBox::information(this,"Собранная глава","Текст этой главы ещё не собран. Запустите «Собрать тексты».");
        return;
    }
    auto *dialog=new ChapterDialog(backend_,database_,account_,project_,0,id,{},nullptr,this);
    dialog->setAttribute(Qt::WA_DeleteOnClose);
    dialog->open();
}

void ProjectCard::openSourceChapter(int row,int column) {
    if (!loaded_ || failed_ || !sourceLoaded_ || column!=1 || row<0 || row>=chapterRows_.size()) return;
    const auto chapter=chapterRows_[row].toObject();
    const auto source=chapter["project_source_id"].toInteger();
    const auto index=chapter["chapter_index"].toInteger();
    if (source<=0 || index<=0) return;
    if (chapter["parse_status"]!="saved" && chapter["parse_status"]!="fuul_toc") {
        QMessageBox::information(this,"Source-глава","Сначала соберите текст этой главы");
        return;
    }
    QList<qint64> indexes;
    for (const auto &v:chapterRows_) {
        const auto item=v.toObject();
        if (item["parse_status"]=="fuul_toc" || (item["parse_status"]=="saved" &&
            (item["text_len"].toInteger()>0 || item["edited_text_len"].toInteger()>0)))
            indexes.append(item["chapter_index"].toInteger());
    }
    if (!indexes.contains(index)) indexes.append(index);
    std::sort(indexes.begin(),indexes.end());
    indexes.erase(std::unique(indexes.begin(),indexes.end()),indexes.end());
    QJsonObject sourceInfo;
    for (const auto &value:sourceRows_)
        if (value.toObject()["id"].toInteger()==source) sourceInfo=value.toObject();
    auto *dialog=new ChapterDialog(backend_,database_,account_,project_,source,index,indexes,
                                   dynamic_cast<Window*>(parentWidget()),this,sourceInfo);
    dialog->setAttribute(Qt::WA_DeleteOnClose);
    connect(dialog,&QDialog::finished,this,[this,dialog,source]{
        if (!dialog->changed()) return;
        cardLog_->record("success","Источник","Ручная копия сохранена",QString("Источник #%1").arg(source));
        qualityPages_->invalidate();
        refreshSource_=source;
        loaded_=false;
        sourceLoaded_=false;
        request();
    });
    dialog->open();
}

void ProjectCard::openTranslation(int row,int column) {
    if (!loaded_ || failed_ || !sourceLoaded_ || column!=4 || row<0 || row>=chapterRows_.size()) return;
    const auto chapter=chapterRows_[row].toObject();
    const auto source=chapter["project_source_id"].toInteger(), index=chapter["chapter_index"].toInteger();
    const auto status=chapter["translation_status"].toString();
    if (source<=0 || index<=0 || chapter["translated_text_len"].toInteger()<=0 ||
        (status!="translated" && status!="edited" && status!="stale")) return;
    auto *dialog=new TranslationDialog(backend_,database_,account_,project_,source,index,chapterRows_,
                                       dynamic_cast<Window*>(parentWidget()),this);
    dialog->setAttribute(Qt::WA_DeleteOnClose);
    connect(dialog,&QDialog::finished,this,[this,dialog,source]{
        if (!dialog->changed()) return;
        cardLog_->record("success","Качество","Перевод сохранён",QString("Источник #%1").arg(source));
        qualityPages_->invalidate();
        refreshSource_=source;
        loaded_=false;
        sourceLoaded_=false;
        request();
    });
    dialog->open();
}
