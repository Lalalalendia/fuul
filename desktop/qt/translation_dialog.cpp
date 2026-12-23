#include "translation_dialog.h"
#include "window.h"
#include <QJsonDocument>
#include <QMessageBox>
#include <QPointer>
#include <QSignalBlocker>
#include <QGuiApplication>
#include <QScreen>

TranslationDialog::TranslationDialog(const QString &backend,const QString &database,qint64 account,qint64 project,
                                     qint64 source,qint64 initial,const QJsonArray &chapters,Window *host,QWidget *parent)
    : QDialog(parent),backend_(backend),database_(database),account_(account),project_(project),source_(source),
      chapters_(chapters),host_(host) {
    setModal(true);
    setWindowTitle("Редактор перевода");
    writable_=host_ && host_->fixtureWritable();
    build();
    connect(tabs_,&QTabWidget::currentChanged,this,[this]{updateControls();});
    if (const auto *screen=parent?QGuiApplication::screenAt(parent->frameGeometry().center()):QGuiApplication::primaryScreen())
        resize(size().boundedTo(screen->availableGeometry().size()-QSize(40,70)));
    timeout_.setSingleShot(true);
    connect(&timeout_,&QTimer::timeout,this,[this]{failure();reader_.kill();});
    connect(&reader_,qOverload<int,QProcess::ExitStatus>(&QProcess::finished),this,&TranslationDialog::receive);
    connect(&reader_,&QProcess::errorOccurred,this,[this](QProcess::ProcessError error){
        if (error==QProcess::FailedToStart) failure();
    });
    connect(&reader_,&QProcess::readyReadStandardError,this,[this]{reader_.readAllStandardError();});
    connect(&reader_,&QProcess::readyReadStandardOutput,this,[this]{
        if (reader_.bytesAvailable()>16*1024*1024) {failure();reader_.kill();}
    });
    bookTimeout_.setSingleShot(true);
    connect(&bookTimeout_,&QTimer::timeout,this,[this]{stopBookQc("Превышено время проверки книги");});
    connect(&bookReader_,qOverload<int,QProcess::ExitStatus>(&QProcess::finished),
            this,&TranslationDialog::receiveBookQc);
    connect(&bookReader_,&QProcess::errorOccurred,this,[this](QProcess::ProcessError error){
        if (error==QProcess::FailedToStart) stopBookQc("Не удалось запустить проверку книги");
    });
    connect(&bookReader_,&QProcess::readyReadStandardError,this,[this]{bookReader_.readAllStandardError();});
    connect(&bookReader_,&QProcess::readyReadStandardOutput,this,[this]{
        if (bookReader_.bytesAvailable()>64*1024*1024) stopBookQc("Превышен размер отчёта");
    });
    for (int i=0;i<chapters_.size();++i)
        if (chapters_[i].toObject()["chapter_index"].toInteger()==initial) {
            const QSignalBlocker block(toc_);
            toc_->setCurrentCell(i,0);
            load(i);
            return;
        }
    failure();
}

TranslationDialog::~TranslationDialog() {
    timeout_.stop();
    bookTimeout_.stop();
    disconnect(&bookReader_,nullptr,this,nullptr);
    if (bookReader_.state()!=QProcess::NotRunning) {
        bookReader_.kill();
        bookReader_.waitForFinished(2000);
    }
    disconnect(&reader_,nullptr,this,nullptr);
    if (reader_.state()!=QProcess::NotRunning) {
        reader_.kill();
        reader_.waitForFinished(2000);
    }
}
bool TranslationDialog::discardChanges() {
    if (saving_) return false;
    if (!dirty_) return true;
    const auto answer=QMessageBox::question(this,"Несохранённые изменения",
        "Отменить несохранённые изменения?",QMessageBox::Discard|QMessageBox::Cancel,QMessageBox::Cancel);
    if (answer!=QMessageBox::Discard) return false;
    dirty_=false;
    return true;
}
void TranslationDialog::select(int row) {
    if (row==row_) return;
    if (reader_.state()!=QProcess::NotRunning || !discardChanges()) {
        const QSignalBlocker block(toc_);
        toc_->setCurrentCell(row_,0);
        return;
    }
    load(row);
}
void TranslationDialog::load(int row) {
    if (saving_ || reader_.state()!=QProcess::NotRunning || row<0 || row>=chapters_.size()) return;
    row_=row;
    chapter_=chapters_[row].toObject()["chapter_index"].toInteger();
    revision_.clear();
    ready_=false;dirty_=false;
    chapterData_={};
    title_->clear();
    rulate_->setText("Rulate: —");
    setCanonical({});
    showQc();
    updateControls();
    status_->setText("Чтение главы…");
    reader_.setProgram(backend_);
    reader_.setArguments({"--card-chapter",database_,QString::number(account_),QString::number(project_),
                          "translation",QString::number(source_),QString::number(chapter_)});
    timeout_.start(12000);
    reader_.start();
    updateControls();
}
void TranslationDialog::receive(int code,QProcess::ExitStatus status) {
    timeout_.stop();
    const auto bytes=reader_.readAllStandardOutput();
    QJsonParseError error;
    const auto doc=QJsonDocument::fromJson(bytes,&error);
    const auto value=doc.object(), row=value["chapter"].toObject();
    if (code!=0 || status!=QProcess::NormalExit || bytes.size()>16*1024*1024 ||
        error.error!=QJsonParseError::NoError || !doc.isObject() ||
        value["kind"].toString()!="translation" || value["account_id"].toInteger(-1)!=account_ ||
        value["project_id"].toInteger()!=project_ || row["project_source_id"].toInteger()!=source_ ||
        row["chapter_index"].toInteger()!=chapter_ || value["revision"].toString().size()!=64) {
        failure();return;
    }
    show(value);
}
void TranslationDialog::failure() {
    timeout_.stop();
    ready_=false;
    updateControls();
    status_->setText("Не удалось прочитать главу; данные недоступны или превышен лимит");
}
void TranslationDialog::show(const QJsonObject &value) {
    chapterData_=value["chapter"].toObject();
    revision_=value["revision"].toString();
    const auto sourceTitle=chapterData_["chapter_title"].toString();
    title_->setText(sourceTitle);
    title_->setToolTip("Оригинал: "+sourceTitle);
    const auto remote=chapterData_["rulate_chapter_id"].toInteger();
    rulate_->setText(remote>0?QString("Rulate: ID %1").arg(remote):"Rulate: прямая связь не указана");
    alignment_->setText(QString("Ревизия: %1. Просмотр provenance ещё не подключён.")
                         .arg(chapterData_["translation_revision_id"].toInteger()));
    auto html=chapterData_["translated_html"].toString();
    const auto text=chapterData_["translated_text"].toString();
    if (html.trimmed().isEmpty() && !text.trimmed().isEmpty())
        html="<p>"+text.toHtmlEscaped().replace("\n","<br>")+"</p>";
    ready_=true;
    dirty_=false;
    setCanonical(html);
    if (text.trimmed().isEmpty()) tabs_->setCurrentIndex(1);
    const auto state=chapterData_["translation_status"].toString();
    toc_->item(row_,3)->setText(state=="edited"?"Отредактирована":text.trimmed().isEmpty()?"Нет перевода":
                                state=="stale"?"Устарела":"Переведена");
    showQc();
    updateControls();
}
void TranslationDialog::updateControls() {
    const bool active=ready_&&!saving_;
    toc_->setEnabled(!saving_&&reader_.state()==QProcess::NotRunning);
    rich_->setReadOnly(!active||!writable_);
    code_->setReadOnly(!active||!writable_);
    save_->setEnabled(active&&writable_&&dirty_&&!bookRunning_&&!html_.trimmed().isEmpty());
    reload_->setEnabled(!saving_&&row_>=0&&reader_.state()==QProcess::NotRunning);
    txt_->setEnabled(active&&!html_.trimmed().isEmpty());
    htmlExport_->setEnabled(active&&!html_.trimmed().isEmpty());
    for (auto *b:formatting_) b->setEnabled(active&&writable_);
    updateFindControls();
    bookQc_->setEnabled(active&&!dirty_&&!bookRunning_&&bookReader_.state()==QProcess::NotRunning);
    bookStop_->setEnabled(bookRunning_);
    const bool aliceReady=active&&writable_&&!dirty_&&!bookRunning_&&host_&&host_->aliceSelectionAvailable()
        && !chapterData_["translated_html"].toString().isEmpty() && tabs_->currentIndex()<=1;
    alice_->setEnabled(aliceReady);
    status_->setText(QString("Глава #%1 | %2%3").arg(chapter_)
        .arg(saving_?"Сохранение…":dirty_?"Есть несохранённые изменения":ready_?"Сохранённый снимок":"Загрузка…")
        .arg(writable_?"":" | только чтение"));
}
void TranslationDialog::save() {
    if (!ready_||!writable_||saving_||bookRunning_||!dirty_||!host_) return;
    saving_=true;
    updateControls();
    const QPointer<TranslationDialog> self(this);
    if (!host_->saveTranslation(account_,project_,source_,chapter_,revision_,html_,[self](bool saved){
        if (!self) return;
        self->saving_=false;
        if (!saved) {
            self->updateControls();
            self->status_->setText("Сохранение не подтверждено; проверьте текст или перечитайте главу");
            return;
        }
        self->changed_=true;
        self->dirty_=false;
        self->clearBookQc();
        self->load(self->row_);
    })) {
        saving_=false;
        updateControls();
        status_->setText("Запись недоступна или превышен лимит HTML тестового режима");
    }
}
void TranslationDialog::reject() {
    if (discardChanges()) QDialog::reject();
}
void TranslationDialog::accept() {
    if (discardChanges()) QDialog::accept();
}
