#include "translation_dialog.h"
#include <QFileDialog>
#include <QJsonDocument>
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
