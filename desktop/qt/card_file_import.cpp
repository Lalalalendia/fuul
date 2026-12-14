#include "project_card.h"
#include "window.h"
#include <QApplication>
#include <QDialogButtonBox>
#include <QElapsedTimer>
#include <QFileDialog>
#include <QFileInfo>
#include <QFormLayout>
#include <QHeaderView>
#include <QHBoxLayout>
#include <QJsonDocument>
#include <QLineEdit>
#include <QProgressDialog>
#include <QPushButton>
#include <QVBoxLayout>

namespace {
struct Options { QString path, pattern; };

Options chooseFile(QWidget *parent) {
    QDialog dialog(parent);
    dialog.setObjectName("source_file_options");
    dialog.setWindowTitle("Загрузить оригинал");
    dialog.resize(700,200);
    QFormLayout form(&dialog);
    auto *path=new QLineEdit;
    path->setObjectName("source_file_path");
    auto *browse=new QPushButton("Обзор…");
    auto *row=new QHBoxLayout;
    row->addWidget(path,1);
    row->addWidget(browse);
    form.addRow("Файл TXT / EPUB:",row);
    auto *pattern=new QLineEdit(QString::fromUtf8(R"(^(?:глава\s+\d+|chapter\s+\d+|第.{1,24}[章节回]))"));
    pattern->setObjectName("source_file_pattern");
    pattern->setMaxLength(512);
    form.addRow("Шаблон заголовков TXT:",pattern);
    auto *hint=new QLabel("TXT должен быть в UTF-8. Очистите шаблон, чтобы импортировать весь TXT как одну главу. Для EPUB используются главы из файла. Импорт создаёт новый источник и не заменяет сохранённые главы. Нужен существующий локальный каталог China Manager.");
    hint->setWordWrap(true);
    form.addRow(hint);
    auto *buttons=new QDialogButtonBox(QDialogButtonBox::Ok|QDialogButtonBox::Cancel);
    buttons->setObjectName("source_file_buttons");
    buttons->button(QDialogButtonBox::Ok)->setText("Предпросмотр");
    form.addRow(buttons);
    QObject::connect(browse,&QPushButton::clicked,&dialog,[&]{
        const auto file=QFileDialog::getOpenFileName(&dialog,"Выберите оригинал",QString(),"Книги (*.txt *.epub)");
        if (!file.isEmpty()) path->setText(file);
    });
    QObject::connect(buttons,&QDialogButtonBox::accepted,&dialog,&QDialog::accept);
    QObject::connect(buttons,&QDialogButtonBox::rejected,&dialog,&QDialog::reject);
    if (dialog.exec()!=QDialog::Accepted || path->text().trimmed().isEmpty()) return {};
    const auto info=QFileInfo(path->text().trimmed());
    if (!info.isAbsolute() || !info.isFile()) return {};
    return {info.absoluteFilePath(),info.suffix().compare("epub",Qt::CaseInsensitive)==0
        ? QString() : pattern->text()};
}

QJsonObject inspect(QWidget *parent,const QString &backend,const Options &options,QString &error) {
    QProgressDialog progress("Чтение оглавления…",QString(),0,0,parent);
    progress.setCancelButton(nullptr);
    progress.setWindowModality(Qt::ApplicationModal);
    progress.show();
    QProcess process;
    process.start(backend,{"--preview-source-file",options.path,options.pattern});
    QElapsedTimer clock;
    clock.start();
    if (!process.waitForStarted(5000)) { error="Не удалось запустить разборщик"; return {}; }
    while (process.state()!=QProcess::NotRunning && clock.elapsed()<120000
           && process.bytesAvailable()<8*1024*1024) {
        process.waitForFinished(100);
        QApplication::processEvents(QEventLoop::ExcludeUserInputEvents);
    }
    if (process.state()!=QProcess::NotRunning) {
        // This is a read-only preview child, never a writer.
        process.kill();
        process.waitForFinished(3000);
        error="Предпросмотр превысил лимит времени или размера";
        return {};
    }
    const auto raw=process.readAllStandardOutput();
    if (process.exitStatus()!=QProcess::NormalExit || process.exitCode()!=0 || raw.size()>8*1024*1024) {
        error=QString::fromUtf8(process.readAllStandardError()).trimmed().left(500);
        if (error.isEmpty()) error="Не удалось разобрать файл";
        return {};
    }
    const auto result=QJsonDocument::fromJson(raw).object();
    if (result["fingerprint"].toString().size()!=64 || result["chapters"].toArray().isEmpty()) {
        error="Некорректное оглавление";
        return {};
    }
    return result;
}

bool approve(QWidget *parent,const QJsonObject &plan) {
    QDialog dialog(parent);
    dialog.setObjectName("source_file_preview");
    dialog.setWindowTitle("Проверка оглавления");
    dialog.resize(750,500);
    auto *layout=new QVBoxLayout(&dialog);
    const auto chapters=plan["chapters"].toArray();
    auto *heading=new QLabel(QString("Файл: %1 · глав: %2").arg(plan["title"].toString()).arg(chapters.size()));
    heading->setTextFormat(Qt::PlainText);
    heading->setWordWrap(true);
    layout->addWidget(heading);
    auto *table=new QTableWidget(chapters.size(),3);
    table->setObjectName("source_preview_toc");
    table->setHorizontalHeaderLabels({"#","Глава","Символов"});
    table->setEditTriggers(QAbstractItemView::NoEditTriggers);
    table->horizontalHeader()->setSectionResizeMode(1,QHeaderView::Stretch);
    for (int i=0;i<chapters.size();++i) {
        const auto item=chapters[i].toObject();
        table->setItem(i,0,new QTableWidgetItem(QString::number(item["index"].toInteger())));
        table->setItem(i,1,new QTableWidgetItem(item["title"].toString()));
        table->setItem(i,2,new QTableWidgetItem(QString::number(item["characters"].toInteger())));
    }
    layout->addWidget(table,1);
    auto *buttons=new QDialogButtonBox(QDialogButtonBox::Ok|QDialogButtonBox::Cancel);
    buttons->setObjectName("source_preview_buttons");
    buttons->button(QDialogButtonBox::Ok)->setText("Импортировать все главы");
    layout->addWidget(buttons);
    QObject::connect(buttons,&QDialogButtonBox::accepted,&dialog,&QDialog::accept);
    QObject::connect(buttons,&QDialogButtonBox::rejected,&dialog,&QDialog::reject);
    return dialog.exec()==QDialog::Accepted;
}
}

void ProjectCard::importFile() {
    if (!importFile_->isEnabled()) return;
    const auto options=chooseFile(this);
    if (options.path.isEmpty()) return;
    QString error;
    const auto plan=inspect(this,backend_,options,error);
    if (plan.isEmpty()) { status_->setText(error); return; }
    if (!approve(this,plan)) return;
    workspace_->setCurrentIndex(1);
    submitControl({{"op","file_import"},{"source",0},{"path",options.path},
        {"pattern",options.pattern},{"fingerprint",plan["fingerprint"]}},0);
}
