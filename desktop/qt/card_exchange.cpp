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
#include <QJsonDocument>
#include <QLineEdit>
#include <QMessageBox>
#include <QProgressDialog>
#include <QPushButton>

namespace {
QString choosePath(QWidget *parent,bool importing) {
    QDialog dialog(parent);
    dialog.setObjectName("chapter_exchange_options");
    dialog.setWindowTitle(importing?"Реимпорт глав":"Экспорт глав");
    dialog.resize(640,170);
    QFormLayout form(&dialog);
    auto *path=new QLineEdit;
    path->setObjectName("chapter_exchange_path");
    auto *browse=new QPushButton("Обзор…");
    auto *row=new QHBoxLayout;
    row->addWidget(path,1);
    row->addWidget(browse);
    form.addRow("ZIP или DOCX:",row);
    auto *hint=new QLabel(importing?
        "Будет показан список изменений перед записью. Реимпорт не отправляет текст на сайты.":
        "Все собранные главы выбранного источника в исходном совместимом формате. Существующий файл не заменяется.");
    hint->setWordWrap(true);
    form.addRow(hint);
    auto *buttons=new QDialogButtonBox(QDialogButtonBox::Ok|QDialogButtonBox::Cancel);
    buttons->setObjectName("chapter_exchange_buttons");
    form.addRow(buttons);
    QObject::connect(browse,&QPushButton::clicked,&dialog,[&]{
        const auto filters=QString("Архив ZIP (*.zip);;Документ Word (*.docx)");
        const auto file=importing?QFileDialog::getOpenFileName(&dialog,"Файл глав",QString(),filters):
            QFileDialog::getSaveFileName(&dialog,"Новый файл глав",QString(),filters,nullptr,
                QFileDialog::DontConfirmOverwrite);
        if (!file.isEmpty()) path->setText(file);
    });
    QObject::connect(buttons,&QDialogButtonBox::accepted,&dialog,&QDialog::accept);
    QObject::connect(buttons,&QDialogButtonBox::rejected,&dialog,&QDialog::reject);
    if (dialog.exec()!=QDialog::Accepted) return {};
    const QFileInfo info(path->text().trimmed());
    if (!info.isAbsolute() || (info.suffix().compare("zip",Qt::CaseInsensitive)!=0
        && info.suffix().compare("docx",Qt::CaseInsensitive)!=0)) return {};
    return info.absoluteFilePath();
}

QJsonObject run(QWidget *parent,const QString &backend,const QStringList &args) {
    QProgressDialog progress("Обработка глав…",QString(),0,0,parent);
    progress.setCancelButton(nullptr);
    progress.setWindowModality(Qt::ApplicationModal);
    progress.setMinimumDuration(0);
    progress.show();
    QProcess process;
    process.start(backend,args);
    if (!process.waitForStarted(5000)) return {};
    // Never kill a writer while it owns a transaction. The common profile
    // lease and modal card prevent another cooperating mutation.
    while (process.state()!=QProcess::NotRunning) {
        process.waitForFinished(100);
        QApplication::processEvents(QEventLoop::ExcludeUserInputEvents);
    }
    if (process.exitStatus()!=QProcess::NormalExit || process.exitCode()!=0) return {};
    const auto bytes=process.readAllStandardOutput();
    if (bytes.size()>8*1024*1024) return {};
    return QJsonDocument::fromJson(bytes).object();
}
}

void ProjectCard::exchangeChapters(const QString &kind) {
    auto *window=dynamic_cast<Window*>(parentWidget());
    if (!window || !window->workspaceRegistry() || !window->fixtureWritable()
        || !loaded_ || !sourceLoaded_ || controlPending_ || selectedSource()<=0) return;
    const bool importing=kind=="import";
    const auto path=choosePath(this,importing);
    if (path.isEmpty()) return;
    const auto source=selectedSource();
    const auto now=QDateTime::currentDateTime().toString("yyyy-MM-dd'T'HH:mm:ss");
    QStringList scope{"--workspace-chapter-exchange",QFileInfo(database_).dir().absolutePath(),
        QString::number(account_),QString::number(project_),QString::number(source)};
    auto invoke=[&](const QString &action,const QString &expected,const QString &consent) {
        auto args=scope;
        args.append({action,path,now,expected,consent});
        controlPending_=true;
        updateControls();
        const auto result=run(this,backend_,args);
        controlPending_=false;
        updateControls();
        return result;
    };
    if (!importing) {
        const auto result=invoke(kind,QString(),"EXPORT_EXCHANGE");
        status_->setText(result["status"]=="EXPORTED" && result["kind"]==kind?
            "Файл глав сохранён. Локальная база не изменена.":"Экспорт не подтверждён: проверьте формат и новый путь.");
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
