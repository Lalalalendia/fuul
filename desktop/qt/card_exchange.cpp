//! Original chapter exchange, explicitly scoped to the ordinary local copy.
#include "project_card.h"
#include "window.h"
#include <QApplication>
#include <QDateTime>
#include <QDialogButtonBox>
#include <QDir>
#include <QFileDialog>
#include <QFileInfo>
#include <QFormLayout>
#include <QHBoxLayout>
#include <QHeaderView>
#include <QVBoxLayout>
#include <QJsonDocument>
#include <QLineEdit>
#include <QMessageBox>
#include <QProgressDialog>
#include <QPushButton>

namespace {
QString choosePath(QWidget *parent,bool importing,bool ready=false) {
    QDialog dialog(parent);
    dialog.setObjectName("chapter_exchange_options");
    dialog.setWindowTitle(ready?"Импорт готового перевода":importing?"Реимпорт глав":"Экспорт глав");
    dialog.resize(640,170);
    QFormLayout form(&dialog);
    auto *path=new QLineEdit;
    path->setObjectName("chapter_exchange_path");
    auto *browse=new QPushButton("Обзор…");
    auto *row=new QHBoxLayout;
    row->addWidget(path,1);
    row->addWidget(browse);
    form.addRow(ready?"TXT, DOCX или EPUB:":"ZIP или DOCX:",row);
    auto *hint=new QLabel(ready?
        "Выберите готовый перевод. TXT/DOCX разбирается по заголовкам «Глава N» или «Chapter N». EPUB — по его оглавлению. Сверьте номера до записи.":importing?
        "Будет показан список изменений перед записью. Реимпорт не отправляет текст на сайты.":
        "Все собранные главы выбранного источника в исходном совместимом формате. Существующий файл не заменяется.");
    hint->setWordWrap(true);
    form.addRow(hint);
    auto *buttons=new QDialogButtonBox(QDialogButtonBox::Ok|QDialogButtonBox::Cancel);
    buttons->setObjectName("chapter_exchange_buttons");
    form.addRow(buttons);
    QObject::connect(browse,&QPushButton::clicked,&dialog,[&]{
        const auto filters=ready?QString("Готовый перевод (*.txt *.docx *.epub)"):
            QString("Архив ZIP (*.zip);;Документ Word (*.docx)");
        const auto file=importing?QFileDialog::getOpenFileName(&dialog,"Файл глав",QString(),filters):
            QFileDialog::getSaveFileName(&dialog,"Новый файл глав",QString(),filters,nullptr,
                QFileDialog::DontConfirmOverwrite);
        if (!file.isEmpty()) path->setText(file);
    });
    QObject::connect(buttons,&QDialogButtonBox::accepted,&dialog,&QDialog::accept);
    QObject::connect(buttons,&QDialogButtonBox::rejected,&dialog,&QDialog::reject);
    if (dialog.exec()!=QDialog::Accepted) return {};
    const QFileInfo info(path->text().trimmed());
    const auto suffix=info.suffix().toLower();
    const QStringList extensions=ready?QStringList{"txt","docx","epub"}:QStringList{"zip","docx"};
    if (!info.isAbsolute() || !extensions.contains(suffix)) return {};
    return info.absoluteFilePath();
}

bool approveReady(QWidget *parent,const QJsonObject &review) {
    const auto rows=review["chapters"].toArray();
    const auto count=review["will_import"].toInteger(-1);
    if (count<=0 || rows.isEmpty()) return false;
    QDialog dialog(parent);
    dialog.setWindowTitle("Проверить готовые переводы");
    dialog.setObjectName("ready_import_review");
    dialog.resize(780,480);
    auto *layout=new QVBoxLayout(&dialog);
    auto *hint=new QLabel(QString("Будет записано %1 из %2 глав. Связанные с Rulate главы защищены. Сверьте номера и заголовки.")
        .arg(count).arg(rows.size()));
    hint->setWordWrap(true);
    layout->addWidget(hint);
    auto *table=new QTableWidget(rows.size(),4);
    table->setObjectName("ready_import_rows");
    table->setHorizontalHeaderLabels({"Номер","Название","Символов","Действие"});
    table->horizontalHeader()->setSectionResizeMode(1,QHeaderView::Stretch);
    table->setEditTriggers(QAbstractItemView::NoEditTriggers);
    for (int i=0;i<rows.size();++i) {
        const auto row=rows.at(i).toObject();
        const auto action=row["action"].toString();
        const auto label=action=="import"?"Импорт":action=="replace"?"Заменить":
            action=="protected"?"Защищена":action=="unchanged"?"Без изменений":"Пропустить";
        const QStringList values{QString::number(row["index"].toInteger()),row["title"].toString(),
            QString::number(row["chars"].toInteger()),QString::fromUtf8(label)};
        for (int j=0;j<values.size();++j) table->setItem(i,j,new QTableWidgetItem(values[j]));
    }
    layout->addWidget(table,1);
    auto *buttons=new QDialogButtonBox(QDialogButtonBox::Ok|QDialogButtonBox::Cancel);
    buttons->button(QDialogButtonBox::Ok)->setText("Записать переводы");
    buttons->button(QDialogButtonBox::Ok)->setAutoDefault(false);
    buttons->button(QDialogButtonBox::Cancel)->setDefault(true);
    layout->addWidget(buttons);
    QObject::connect(buttons,&QDialogButtonBox::accepted,&dialog,&QDialog::accept);
    QObject::connect(buttons,&QDialogButtonBox::rejected,&dialog,&QDialog::reject);
    return dialog.exec()==QDialog::Accepted;
}

QJsonObject run(QWidget *parent,const QString &backend,const QStringList &args) {
    QProgressDialog progress("Обработка глав…",QString(),0,0,parent);
    progress.setCancelButton(nullptr);
    progress.setWindowModality(Qt::ApplicationModal);
    progress.setMinimumDuration(0);
    progress.show();
    QProcess process;
    process.start(backend,args);
    if (!process.waitForStarted(5000)) {
        return {{"bridge_error",QString("Bridge start failed: %1").arg(process.errorString())}};
    }
    // Never kill a writer while it owns a transaction. The common profile
    // lease and modal card prevent another cooperating mutation.
    while (process.state()!=QProcess::NotRunning) {
        process.waitForFinished(100);
        QApplication::processEvents(QEventLoop::ExcludeUserInputEvents);
    }
    if (process.exitStatus()!=QProcess::NormalExit || process.exitCode()!=0) {
        const auto detail=QString::fromUtf8(process.readAllStandardError()).simplified().left(500);
        return {{"bridge_error",QString("Bridge exit %1/%2: %3").arg(int(process.exitStatus()))
            .arg(process.exitCode()).arg(detail)}};
    }
    const auto bytes=process.readAllStandardOutput();
    if (bytes.size()>8*1024*1024) return {{"bridge_error","Oversized bridge response"}};
    QJsonParseError error;
    const auto doc=QJsonDocument::fromJson(bytes,&error);
    if (error.error!=QJsonParseError::NoError || !doc.isObject())
        return {{"bridge_error",QString("Invalid bridge JSON: %1").arg(error.errorString())}};
    return doc.object();
}
}

void ProjectCard::exportRulateBook() {
    if (!exportBook_->isEnabled()) return;
    auto path=QFileDialog::getSaveFileName(this,"Сохранить личную копию Rulate",
        QString("rulate-project-%1.zip").arg(project_),"Архив Rulate (*.zip)",nullptr,
        QFileDialog::DontConfirmOverwrite);
    if (path.isEmpty()) return;
    if (!path.endsWith(".zip",Qt::CaseInsensitive)) path+=".zip";
    const QStringList args{"--workspace-chapter-exchange",QFileInfo(database_).dir().absolutePath(),
        QString::number(account_),QString::number(project_),"0","rulate-book",path,
        QDateTime::currentDateTime().toString("yyyy-MM-dd'T'HH:mm:ss"),"-","EXPORT_RULATE_BOOK"};
    controlPending_=true;
    updateControls();
    const auto receipt=run(this,backend_,args);
    controlPending_=false;
    updateControls();
    if (receipt["status"]!="EXPORTED" || receipt["kind"]!="rulate-book") {
        QMessageBox::warning(this,"Архив Rulate","Экспорт не подтверждён: "+receipt["bridge_error"].toString());
        return;
    }
    const auto result=receipt["result"].toObject();
    const auto message=QString("Архив: %1\nТексты глав: %2\nОтсутствуют: %3\nОбложка: %4\nМетаданные: %5\n%6")
        .arg(result["complete"].toBool()?"ПОЛНЫЙ":"НЕПОЛНЫЙ")
        .arg(result["chapters_saved"].toInteger()).arg(result["chapters_missing"].toInteger())
        .arg(result["cover_saved"].toBool()?"сохранена":"не скачана")
        .arg(result["metadata_complete"].toBool()?"проверены":"неполные").arg(path);
    QMessageBox::information(this,"Архив Rulate",message);
}

void ProjectCard::exchangeChapters(const QString &kind) {
    auto *window=dynamic_cast<Window*>(parentWidget());
    if (!window || !window->workspaceRegistry() || !window->fixtureWritable()
        || !loaded_ || !sourceLoaded_ || controlPending_ || selectedSource()<=0) return;
    const bool ready=kind=="ready";
    const bool importing=kind=="import" || ready;
    const auto path=choosePath(this,importing,ready);
    if (path.isEmpty()) return;
    const auto source=selectedSource();
    const auto now=QDateTime::currentDateTime().toString("yyyy-MM-dd'T'HH:mm:ss");
    QStringList scope{"--workspace-chapter-exchange",QFileInfo(database_).dir().absolutePath(),
        QString::number(account_),QString::number(project_),QString::number(source)};
    auto invoke=[&](const QString &action,const QString &expected,const QString &consent) {
        auto args=scope;
        // Keep the positional argument present even in a Windows command line.
        // Read/export actions ignore it; a write still requires the exact fingerprint.
        args.append({action,path,now,expected.isEmpty()?QStringLiteral("-"):expected,consent});
        controlPending_=true;
        updateControls();
        const auto result=run(this,backend_,args);
        controlPending_=false;
        updateControls();
        return result;
    };
    if (!importing) {
        const auto result=invoke(kind,QString(),"EXPORT_EXCHANGE");
        const auto diagnostic=result["bridge_error"].toString();
        status_->setProperty("exchange_diagnostic",diagnostic);
        status_->setTextFormat(Qt::PlainText);
        if (result["status"]=="EXPORTED" && result["kind"]==kind)
            status_->setText("Файл глав сохранён. Локальная база не изменена.");
        else
            status_->setText("Экспорт не подтверждён: проверьте формат и новый путь. "+diagnostic);
        return;
    }
    if (ready) {
        const bool replace=QMessageBox::question(this,"Конфликты перевода",
            "Заменять существующие несвязанные с Rulate переводы? Нет — пропускать конфликты. "
            "Опубликованные, связанные и неопределённые главы не заменяются.",
            QMessageBox::Yes|QMessageBox::No,QMessageBox::No)==QMessageBox::Yes;
        const auto preview=invoke("ready-preview",QString(),replace?"READ_READY_REPLACE":"READ_READY_SKIP");
        const auto fingerprint=preview["fingerprint"].toString();
        if (fingerprint.size()!=64 || preview["will_import"].toInteger(-1)<=0) {
            status_->setText("Нет доступных глав для импорта либо разбор файла не подтверждён.");
            return;
        }
        if (!approveReady(this,preview)) return;
        const auto result=invoke("ready-import",fingerprint,replace?"IMPORT_READY_REPLACE":"IMPORT_READY_SKIP");
        if (result["status"]!="READY_IMPORTED" || result["fingerprint"]!=fingerprint) {
            status_->setText("Импорт готового перевода не подтверждён.");
            return;
        }
        refreshSource_=source;
        loaded_=false;
        sourceLoaded_=false;
        updateControls();
        request();
        return;
    }
    const auto preview=invoke("preview",QString(),"READ_EXCHANGE");
    const auto fingerprint=preview["fingerprint"].toString();
    const auto count=preview["chapter_count"].toInteger(-1);
    if (fingerprint.size()!=64 || count<=0 || !preview["same_source"].isBool()) {
        status_->setText("Реимпорт отклонён. Проверьте формат и состояние глав.");
        return;
    }
    const bool same=preview["same_source"].toBool();
    const auto message=QString("Тип: %1. Глав: %2. Существующих: %3. Новых: %4.\n%5\n"
        "Изменения будут внесены только в выбранный источник. Перед записью создаётся резервная копия. Продолжить?")
        .arg(preview["kind"]=="source"?"исходники":"переводы").arg(count)
        .arg(preview["existing"].toInteger()).arg(preview["new"].toInteger())
        .arg(same?"Источник совпадает.":"ВНИМАНИЕ: файл другого источника. Применить по номерам глав?");
    if (QMessageBox::question(this,"Подтвердить реимпорт",message,
        QMessageBox::Yes|QMessageBox::No,QMessageBox::No)!=QMessageBox::Yes) return;
    const auto result=invoke("import",fingerprint,same?"IMPORT_SAME_SOURCE":"IMPORT_OTHER_SOURCE");
    if (result["status"]!="IMPORTED" || result["fingerprint"]!=fingerprint) {
        status_->setText("Реимпорт не подтверждён; перечитайте данные перед повтором.");
        return;
    }
    refreshSource_=source;
    loaded_=false;
    sourceLoaded_=false;
    updateControls();
    request();
}
