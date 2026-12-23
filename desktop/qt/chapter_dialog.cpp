#include "chapter_dialog.h"
#include "window.h"
#include <QFileDialog>
#include <QDialogButtonBox>
#include <QSplitter>
#include <QVBoxLayout>
#include <QJsonDocument>
#include <QMessageBox>
#include <QPointer>
#include <QRegularExpression>
#include <QSaveFile>
#include <QTextDocument>
#include <utility>

ChapterDialog::ChapterDialog(const QString &backend,const QString &database,qint64 account,qint64 project,
                             qint64 source,qint64 chapter,QList<qint64> indexes,Window *host,QWidget *parent,
                             const QJsonObject &sourceInfo)
    : QDialog(parent),backend_(backend),database_(database),account_(account),project_(project),source_(source),
      indexes_(std::move(indexes)),sourceInfo_(sourceInfo),host_(host),chapter_(chapter) {
    setModal(true);
    writable_ = source_>0 && host_ && host_->fixtureWritable();
    if (source_>0) buildSource();
    else buildRulate();
    timeout_.setSingleShot(true);
    connect(&timeout_,&QTimer::timeout,this,[this]{
        failure();
        process_.kill();
    });
    connect(&process_,qOverload<int,QProcess::ExitStatus>(&QProcess::finished),this,&ChapterDialog::receive);
    connect(&process_,&QProcess::errorOccurred,this,[this](QProcess::ProcessError error){
        if (error==QProcess::FailedToStart) failure();
    });
    connect(&process_,&QProcess::readyReadStandardError,this,[this]{process_.readAllStandardError();});
    connect(&process_,&QProcess::readyReadStandardOutput,this,[this]{
        if (process_.bytesAvailable()>16*1024*1024) { failure();process_.kill(); }
    });
    load(chapter_);
}

ChapterDialog::~ChapterDialog() {
    timeout_.stop();
    disconnect(&process_,nullptr,this,nullptr);
    if (process_.state()!=QProcess::NotRunning) {
        process_.kill();
        process_.waitForFinished(2000);
    }
}

void ChapterDialog::load(qint64 chapter) {
    if (saving_ || process_.state()!=QProcess::NotRunning) return;
    chapter_=chapter;
    ready_=false;
    revision_.clear();
    if (editor_) { editor_->clear(); editor_->document()->setModified(false); }
    if (browser_) browser_->clear();
    row_ = {};
    title_->setText("Загрузка…");
    meta_->clear();
    updateControls();
    QStringList args{"--card-chapter",database_,QString::number(account_),QString::number(project_)};
    if (source_>0) args << "source" << QString::number(source_) << QString::number(chapter_);
    else args << "rulate" << QString::number(chapter_);
    process_.setProgram(backend_);
    process_.setArguments(args);
    timeout_.start(12000);
    process_.start();
}

void ChapterDialog::receive(int code,QProcess::ExitStatus status) {
    timeout_.stop();
    const auto bytes=process_.readAllStandardOutput();
    QJsonParseError error;
    const auto doc=QJsonDocument::fromJson(bytes,&error);
    const auto value=doc.object(), row=value["chapter"].toObject();
    if (code!=0 || status!=QProcess::NormalExit || bytes.size()>16*1024*1024 ||
        error.error!=QJsonParseError::NoError || !doc.isObject() ||
        value["account_id"].toInteger(-1)!=account_ || value["project_id"].toInteger()!=project_) {
        failure();return;
    }
    if (source_>0) {
        if (value["kind"].toString()!="source" || row["project_source_id"].toInteger()!=source_ ||
            row["chapter_index"].toInteger()!=chapter_ || value["revision"].toString().size()!=64) {
            failure();return;
        }
        showSource(value);
    } else {
        if (value["kind"].toString()!="rulate" || row["rulate_chapter_id"].toInteger()!=chapter_) {
            failure();return;
        }
        showRulate(value);
    }
}

void ChapterDialog::failure() {
    timeout_.stop();
    ready_=false;
    title_->setText("Не удалось прочитать сохранённую главу");
    meta_->setText("Данные недоступны, изменились или превышают лимит просмотра");
    updateControls();
}

void ChapterDialog::showSource(const QJsonObject &value) {
    row_=value["chapter"].toObject();
    revision_=value["revision"].toString();
    const auto title=row_["chapter_title"].toString();
    const auto original=row_["source_text"].toString(),normalized=row_["normalized_source_text"].toString();
    const auto current=!row_["edited_at"].toString().trimmed().isEmpty() ? row_["edited_source_text"].toString() :
                       normalized.isEmpty()?original:normalized;
    title_->setText(title);
    setWindowTitle(QString("Источник #%1 — %2").arg(chapter_).arg(title));
    meta_->setText(QString("Глава #%1 | %2").arg(chapter_).arg(row_["chapter_url"].toString()));
    editor_->setPlainText(current);
    editor_->document()->setModified(false);
    ready_=true;
    updateControls();
}
void ChapterDialog::showRulate(const QJsonObject &value) {
    const auto row=value["chapter"].toObject();
    const auto title=row["chapter_title"].toString();
    setWindowTitle("Собранная глава Rulate — "+title);
    title_->setText(title);
    auto note=QString("Локальная копия из базы данных. Интернет не требуется.");
    const auto fetched=row["fetched_at"].toString();
    if (!fetched.isEmpty()) note+="  Собрана: "+fetched+".";
    if (row["sync_status"].toString()=="error") note+="  Последняя попытка обновления завершилась ошибкой.";
    meta_->setText(note);
    browser_->setHtml(row["chapter_html"].toString());
    ready_=true;
}

void ChapterDialog::updateControls() {
    if (!editor_) return;
    const auto pos=indexes_.indexOf(chapter_);
    const bool active=ready_&&!saving_;
    prev_->setEnabled(active&&pos>0);
    next_->setEnabled(active&&pos>=0&&pos+1<indexes_.size());
    editor_->setReadOnly(!active||!writable_);
    save_->setEnabled(active&&writable_&&!editor_->toPlainText().trimmed().isEmpty());
    reset_->setEnabled(active&&writable_);
    export_->setEnabled(active&&!editor_->toPlainText().trimmed().isEmpty());
    close_->setEnabled(!saving_);
    recollect_->setEnabled(active && writable_ && host_ && !editor_->document()->isModified()
        && row_["parse_status"]=="saved" && !row_["source_text"].toString().trimmed().isEmpty()
        && !row_["chapter_url"].toString().isEmpty() && sourceInfo_["id"].toInteger()==source_
        && host_->publicRecollectAvailable(sourceInfo_));
    const auto copy=!row_["edited_at"].toString().trimmed().isEmpty() ? "ручная копия сохранена" :
        !row_["normalized_source_text"].toString().isEmpty() ? "нормализованная рабочая копия" :
        row_["parse_status"]=="fuul_toc" ? "текст ещё не собран — можно вставить вручную" : "parser-original";
    status_->setText(QString("Символов: %1 | %2%3%4").arg(editor_->toPlainText().toUcs4().size()).arg(copy)
        .arg(editor_->document()->isModified()?" | есть несохранённые изменения":"")
        .arg(saving_?" | сохранение…":!writable_?" | только чтение":""));
}

bool ChapterDialog::confirmLeave(qint64 next,bool close) {
    if (saving_) return false;
    if (!editor_ || !editor_->document()->isModified()) return true;
    const auto answer=QMessageBox::question(this,"Несохранённые изменения",
        "В текущей source-главе есть несохранённые изменения.",
        QMessageBox::Save|QMessageBox::Discard|QMessageBox::Cancel,QMessageBox::Save);
    if (answer==QMessageBox::Save) saveCopy(next,close);
    if (answer!=QMessageBox::Discard) return false;
    editor_->document()->setModified(false);
    return true;
}

void ChapterDialog::navigate(int delta) {
    const auto pos=indexes_.indexOf(chapter_),next=pos+delta;
    if (!ready_ || pos<0 || next<0 || next>=indexes_.size()) return;
    const auto target=indexes_[next];
    if (confirmLeave(target,false)) load(target);
}

void ChapterDialog::saveCopy(qint64 next,bool close) {
    if (!ready_ || !writable_ || saving_ || !host_) return;
    const auto text=editor_->toPlainText();
    if (text.trimmed().isEmpty()) return;
    saving_=true;
    updateControls();
    const QPointer<ChapterDialog> self(this);
    const bool sent=host_->saveSourceCopy(account_,project_,source_,chapter_,revision_,text,[self,next,close](bool saved){
        if (!self) return;
        self->saving_=false;
        if (!saved) {
            self->updateControls();
            self->status_->setText("Сохранение не подтверждено: перечитайте главу перед повтором");
            return;
        }
        self->changed_=true;
        self->editor_->document()->setModified(false);
        if (close) { self->QDialog::accept(); return; }
        self->load(next>0?next:self->chapter_);
    });
    if (!sent) {
        saving_=false;
        updateControls();
        status_->setText("Запись недоступна или превышен лимит текста тестового режима");
    }
}
void ChapterDialog::accept() {
    if (confirmLeave(0,true)) QDialog::accept();
}
void ChapterDialog::reject() {
    if (confirmLeave(0,true)) QDialog::reject();
}
void ChapterDialog::exportText() {
    if (!ready_ || saving_ || !editor_) return;
    auto title=row_["chapter_title"].toString();
    title.replace(QRegularExpression(R"([<>:"/\\|?*])"),"_");
    const auto name=QString("%1 - %2.txt").arg(chapter_,4,10,QChar('0')).arg(title);
    const auto path=QFileDialog::getSaveFileName(this,"Экспорт source-главы в TXT",name,"Text files (*.txt)");
    if (path.isEmpty()) return;
    QSaveFile file(path);
    const auto bytes=editor_->toPlainText().toUtf8();
    if (!file.open(QIODevice::WriteOnly) || file.write(bytes)!=bytes.size() || !file.commit()) {
        status_->setText("Не удалось сохранить TXT");
        return;
    }
    status_->setText("TXT сохранён: "+path);
}

void ChapterDialog::recollect() {
    if (!recollect_->isEnabled() || !host_ || editor_->document()->isModified()) return;
    const auto chapter=chapter_;
    const auto revision=revision_;
    const auto url=row_["chapter_url"].toString();
    const auto current=editor_->toPlainText();
    if (QMessageBox::question(this,"Повторный сбор",
        "Повторно прочитать сохранённый адрес этой главы обычным HTTPS? "
        "Собирайте только разрешённые материалы. Исходный текст, перевод и база не будут изменены при чтении.",
        QMessageBox::Yes|QMessageBox::No,QMessageBox::No)!=QMessageBox::Yes) return;
    const auto result=host_->previewPublicChapter(sourceInfo_,account_,project_,chapter,revision,url,this);
    updateControls();
    if (result.isEmpty()) {
        status_->setText("Повторный сбор не подтверждён или остановлен. Сохранённые данные не изменены.");
        return;
    }
    if (result["status"]=="UNCHANGED") {
        status_->setText("Повторный сбор: рабочий текст совпадает. Запись не выполнялась.");
        return;
    }
    const auto text=result["text"].toString();
    if (text==current) {
        status_->setText("Повторный сбор: изменений текста нет.");
        return;
    }
    QDialog preview(this);
    preview.setWindowTitle("Повторный сбор — сравнение главы");
    preview.setObjectName("chapter_recollect_preview");
    preview.resize(1000,650);
    auto *root=new QVBoxLayout(&preview);
    auto *note=new QLabel(QString("Текущая копия: %1 символов · получено: %2. "
        "Исходник парсера сохранится. Если затем сохранить рабочую копию, прежняя ручная копия будет заменена, "
        "а готовый перевод сохранится с отметкой «Устарела».")
        .arg(current.toUcs4().size()).arg(text.toUcs4().size()));
    note->setWordWrap(true);
    note->setTextFormat(Qt::PlainText);
    root->addWidget(note);
    if (!result["warning"].toString().isEmpty()) {
        auto *warning=new QLabel("Предупреждение парсера: "+result["warning"].toString());
        warning->setTextFormat(Qt::PlainText);
        warning->setWordWrap(true);
        root->addWidget(warning);
    }
    auto *split=new QSplitter;
    for (int i=0;i<2;++i) {
        auto *pane=new QWidget;
        auto *layout=new QVBoxLayout(pane);
        layout->addWidget(new QLabel(i==0?"Текущая рабочая копия":"Повторно полученный текст"));
        auto *field=new QPlainTextEdit(i==0?current:text);
        field->setReadOnly(true);
        layout->addWidget(field,1);
        split->addWidget(pane);
    }
    root->addWidget(split,1);
    auto *buttons=new QDialogButtonBox(QDialogButtonBox::Ok|QDialogButtonBox::Cancel);
    buttons->button(QDialogButtonBox::Ok)->setText("Принять в редактор");
    buttons->button(QDialogButtonBox::Ok)->setAutoDefault(false);
    buttons->button(QDialogButtonBox::Cancel)->setDefault(true);
    root->addWidget(buttons);
    connect(buttons,&QDialogButtonBox::accepted,&preview,&QDialog::accept);
    connect(buttons,&QDialogButtonBox::rejected,&preview,&QDialog::reject);
    if (preview.exec()!=QDialog::Accepted || chapter_!=chapter || revision_!=revision ||
        editor_->document()->isModified() || editor_->toPlainText()!=current ||
        !host_->fixtureWritable()) return;
    editor_->setPlainText(text);
    editor_->document()->setModified(true);
    updateControls();
    status_->setText("Полученный текст принят в редактор. Для записи нажмите «Сохранить копию».");
}
