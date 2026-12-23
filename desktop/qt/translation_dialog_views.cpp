#include "translation_dialog.h"
#include <QFileDialog>
#include <QJsonDocument>
#include <QSignalBlocker>
#include <QList>
#include <QRegularExpression>
#include <QSaveFile>
#include <QTextDocument>
#include <QTextCursor>
#include <utility>
#include <QUrl>

namespace {
class OfflineDocument final : public QTextDocument {
protected:
    QVariant loadResource(int,const QUrl &) override { return {}; }
};
}

void TranslationDialog::setCanonical(QString html) {
    html_=std::move(html);
    materialize();
}
void TranslationDialog::materialize() {
    syncing_=true;
    // Keep only the visible Qt document populated. Switching views does not
    // rewrite the canonical string unless the user actually edited a view.
    preview_->clear();rich_->clear();code_->clear();
    switch (tabs_->currentIndex()) {
    case 0: preview_->setHtml(html_);break;
    case 1: rich_->setHtml(html_);break;
    case 2: code_->setPlainText(html_);break;
    default: break;
    }
    syncing_=false;
    findStatus_->clear();
}
void TranslationDialog::onRichChanged() {
    if (syncing_ || !ready_ || !writable_ || saving_ || tabs_->currentIndex()!=1) return;
    html_=rich_->toHtml();
    dirty_=true;
    showQc();
    updateControls();
}
void TranslationDialog::onCodeChanged() {
    if (syncing_ || !ready_ || !writable_ || saving_ || tabs_->currentIndex()!=2) return;
    html_=code_->toPlainText();
    dirty_=true;
    showQc();
    updateControls();
}
void TranslationDialog::exportFile(bool html) {
    if (!ready_ || saving_) return;
    // Use the canonical HTML for HTML export; for TXT, materialize an isolated
    // offline document without opening links or loading external resources.
    QString content=html_;
    if (!html) {
        if (!dirty_) content=chapterData_["translated_text"].toString();
        else {
            OfflineDocument doc;
            doc.setHtml(html_);
            content=doc.toPlainText();
        }
    }
    const auto path=QFileDialog::getSaveFileName(this,"Экспорт перевода",
        QString("chapter_%1.%2").arg(chapter_).arg(html?"html":"txt"),html?"HTML (*.html)":"Text files (*.txt)");
    if (path.isEmpty()) return;
    QSaveFile file(path);
    const auto bytes=content.toUtf8();
    if (!file.open(QIODevice::WriteOnly) || file.write(bytes)!=bytes.size() || !file.commit()) {
        status_->setText("Не удалось сохранить файл");
        return;
    }
    status_->setText("Экспорт сохранён: "+path);
}
void TranslationDialog::findForeign(bool backwards) {
    if (!ready_) return;
    QStringList patterns;
    if (latin_->isChecked()) patterns<<"[A-Za-z]+";
    if (cjk_->isChecked()) patterns<<R"([\p{Han}\p{Hiragana}\p{Katakana}\p{Hangul}]+)";
    if (patterns.isEmpty()) {findStatus_->setText("Выберите алфавит");return;}
    const auto expression=QRegularExpression(patterns.join("|"));
    if (!expression.isValid()) {findStatus_->setText("Поиск недоступен");return;}
    const QTextDocument::FindFlags flags=backwards?QTextDocument::FindFlags(QTextDocument::FindBackward):QTextDocument::FindFlags{};
    QTextDocument *doc=nullptr;
    QTextCursor start;
    switch (tabs_->currentIndex()) {
    case 0: doc=preview_->document();start=preview_->textCursor();break;
    case 1: doc=rich_->document();start=rich_->textCursor();break;
    case 2: doc=code_->document();start=code_->textCursor();break;
    default: return;
    }
    auto hit=doc->find(expression,start,flags);
    if (hit.isNull()) {
        start.movePosition(backwards?QTextCursor::End:QTextCursor::Start);
        hit=doc->find(expression,start,flags);
    }
    if (hit.isNull()) {findStatus_->setText("Найдено: 0");return;}
    if (tabs_->currentIndex()==0) preview_->setTextCursor(hit);
    else if (tabs_->currentIndex()==1) rich_->setTextCursor(hit);
    else code_->setTextCursor(hit);
    findStatus_->setText("Найдено: "+hit.selectedText());
}
void TranslationDialog::showQc() {
    issues_->clear();
    if (dirty_) {
        qcSummary_->setText("QC: сохранённые результаты устарели");
        return;
    }
    const auto qc=QJsonDocument::fromJson(chapterData_["translation_qc_json"].toString().toUtf8()).object();
    if (qc.isEmpty()) {
        qcSummary_->setText("QC: нет сохранённого результата");
        return;
    }
    qcSummary_->setText("QC: сохранённый результат · "+qc["severity"].toString());
    for (const auto &item:qc["issues"].toArray()) {
        const auto issue=item.toObject();
        issues_->addItem("["+issue["key"].toString()+"] "+issue["hit"].toString());
    }
}

namespace {
QTextDocument::FindFlags literalFlags(bool matchCase,bool wholeWords,bool backwards=false) {
    QTextDocument::FindFlags flags;
    if (matchCase) flags|=QTextDocument::FindCaseSensitively;
    if (wholeWords) flags|=QTextDocument::FindWholeWords;
    if (backwards) flags|=QTextDocument::FindBackward;
    return flags;
}
}

void TranslationDialog::updateFindControls() {
    const bool active=ready_&&!saving_;
    toggleFind_->setEnabled(active);
    findText_->setEnabled(active);
    const bool query=active&&!findText_->text().isEmpty();
    findNext_->setEnabled(query);
    findPrev_->setEnabled(query);
    replaceText_->setEnabled(active&&writable_);
    replaceOne_->setEnabled(query&&writable_);
    replaceAll_->setEnabled(query&&writable_);
}

void TranslationDialog::findLiteral(bool backwards) {
    const auto query=findText_->text();
    if (!ready_||saving_||query.isEmpty()) return;
    if (tabs_->currentIndex()>1) tabs_->setCurrentIndex(writable_?1:0);
    auto *view=tabs_->currentIndex()==1?rich_:preview_;
    const auto flags=literalFlags(matchCase_->isChecked(),wholeWords_->isChecked(),backwards);
    auto hit=view->document()->find(query,view->textCursor(),flags);
    if (hit.isNull()) {
        QTextCursor start(view->document());
        start.movePosition(backwards?QTextCursor::End:QTextCursor::Start);
        hit=view->document()->find(query,start,flags);
    }
    if (hit.isNull()) {literalStatus_->setText("Совпадений нет");return;}
    view->setTextCursor(hit);
    view->ensureCursorVisible();
    literalStatus_->setText("Найдено: "+hit.selectedText());
}

void TranslationDialog::replaceLiteral(bool all) {
    const auto query=findText_->text(), replacement=replaceText_->text();
    if (!ready_||!writable_||saving_||query.isEmpty()) return;
    if (tabs_->currentIndex()!=1) tabs_->setCurrentIndex(1);
    auto *doc=rich_->document();
    const auto flags=literalFlags(matchCase_->isChecked(),wholeWords_->isChecked());
    QList<QPair<int,int>> changes;
    qint64 delta=0;
    const auto append=[&](const QTextCursor &hit) {
        if (hit.selectedText()==replacement) return;
        const int start=hit.selectionStart(),end=hit.selectionEnd();
        changes.append({start,end});
        delta+=replacement.size()-(end-start);
    };
    if (all) {
        QTextCursor cursor(doc);
        auto hit=doc->find(query,cursor,flags);
        while (!hit.isNull()) {
            append(hit);
            if (changes.size()>10000) {
                literalStatus_->setText("Слишком много замен; уточните запрос");
                return;
            }
            hit=doc->find(query,hit,flags);
        }
    } else {
        const auto selected=rich_->textCursor();
        QTextCursor from(doc);
        from.setPosition(selected.selectionStart());
        auto hit=doc->find(query,from,flags);
        if (hit.isNull()) hit=doc->find(query,QTextCursor(doc),flags);
        if (!hit.isNull()) append(hit);
    }
    if (changes.isEmpty()) {literalStatus_->setText("Нет изменений");return;}
    if (qint64(doc->characterCount())+delta>1000000) {
        literalStatus_->setText("Результат слишком велик; уменьшите объём замены");
        return;
    }
    {
        const QSignalBlocker blocker(rich_);
        QTextCursor cursor(doc);
        cursor.beginEditBlock();
        for (auto it=changes.crbegin();it!=changes.crend();++it) {
            cursor.setPosition(it->first);
            cursor.setPosition(it->second,QTextCursor::KeepAnchor);
            cursor.insertText(replacement);
        }
        cursor.endEditBlock();
        rich_->setTextCursor(cursor);
    }
    // Same manual rich-editor save path; no writes or raw HTML tag replacement.
    onRichChanged();
    literalStatus_->setText(QString("Заменено: %1 · изменения не сохранены").arg(changes.size()));
}

void TranslationDialog::clearBookQc() {
    global_->clear();
    bookSummary_->setText("Проверка сохранённых глав не запускалась");
}

void TranslationDialog::startBookQc() {
    if (!ready_||dirty_||saving_||bookRunning_||bookReader_.state()!=QProcess::NotRunning) return;
    bookAbort_.clear();
    global_->clear();
    bookRunning_=true;
    bookSummary_->setText("Локальная проверка сохранённых глав…");
    bookReader_.setProgram(backend_);
    bookReader_.setArguments({"--card-quick-review",database_,QString::number(account_),QString::number(project_)});
    bookTimeout_.start(120000);
    bookReader_.start();
    updateControls();
}

void TranslationDialog::stopBookQc(const QString &reason) {
    if (!bookRunning_) return;
    bookAbort_=reason;
    bookTimeout_.stop();
    bookRunning_=false;
    if (bookReader_.state()!=QProcess::NotRunning) bookReader_.kill();
    global_->clear();
    bookSummary_->setText(reason+" · отчёт не принят");
    updateControls();
}

void TranslationDialog::receiveBookQc(int code,QProcess::ExitStatus status) {
    bookTimeout_.stop();
    const auto bytes=bookReader_.readAllStandardOutput();
    if (!bookRunning_) {updateControls();return;}
    QJsonParseError error;
    const auto doc=QJsonDocument::fromJson(bytes,&error);
    const auto value=doc.object();
    const auto total=value["chapters"].toInteger(-1),checked=value["checked"].toInteger(-1);
    const auto findings=value["findings"].toArray();
    if (code!=0||status!=QProcess::NormalExit||bytes.size()>64*1024*1024||
        error.error!=QJsonParseError::NoError||!doc.isObject()||
        value["account_id"].toInteger(-1)!=account_||value["project_id"].toInteger()!=project_||
        value["mode"]!="quick"||value["cache_written"]!=QJsonValue(false)||
        total<0||total>20000||checked<0||checked>total||
        !value["findings"].isArray()||findings.size()>100000) {
        stopBookQc("Не удалось подтвердить отчёт проверки");
        return;
    }
    for (const auto &entry:findings) {
        const auto row=entry.toObject();
        if (!entry.isObject()||row["layer"]!="quick"||
            row["project_source_id"].toInteger()<=0||row["chapter_index"].toInteger()<=0||
            !row["code"].isString()||!row["severity"].isString()||!row["message"].isString()) {
            stopBookQc("Некорректная запись отчёта");
            return;
        }
    }
    constexpr int visibleLimit=1000;
    for (qsizetype i=0;i<qMin<qsizetype>(findings.size(),visibleLimit);++i) {
        const auto row=findings[i].toObject();
        auto *item=new QListWidgetItem(QString("Источник #%1 / глава %2 · [%3] %4")
            .arg(row["project_source_id"].toInteger()).arg(row["chapter_index"].toInteger())
            .arg(row["severity"].toString(),row["message"].toString().left(300)),global_);
        item->setToolTip(row["code"].toString()+": "+row["message"].toString().left(1000));
    }
    bookRunning_=false;
    bookSummary_->setText(QString("Сохранённые главы: проверено %1 из %2 · проблем: %3%4")
        .arg(checked).arg(total).arg(findings.size())
        .arg(findings.size()>visibleLimit?QString(" · показано %1; полный список во вкладке Перепроверка").arg(visibleLimit):QString()));
    updateControls();
}
