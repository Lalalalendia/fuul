//! Ordinary workspace public-source preview and explicit missing-chapter selection.
#include "window.h"
#include <QApplication>
#include <QDialogButtonBox>
#include <QDir>
#include <QFileInfo>
#include <QHeaderView>
#include <QJsonDocument>
#include <QMessageBox>
#include <QProgressDialog>
#include <QRegularExpression>
#include <QSet>
#include <QTableWidget>
#include <QVBoxLayout>
#include <utility>

namespace {
bool supported(const QJsonObject &source) {
    const auto domain=source["domain"].toString();
    const auto url=source["source_url"].toString();
    const QRegularExpression book("^https://(?:www\\.)?(69shuba\\.com|101kanshu\\.com|101kks\\.com)/book/[0-9]{1,20}(?:\\.html?|/index\\.html|/)?$");
    const auto match=book.match(url);
    const auto host=domain.startsWith("www.")?domain.mid(4):domain;
    return match.hasMatch() && host==match.captured(1) && source["id"].toInteger()>0
        && source["catalog_kind"].isNull();
}

QJsonObject readReview(QWidget *parent,const QString &program,const QStringList &scope) {
    auto args=scope;
    args.prepend("--workspace-source-review");
    QProgressDialog wait("Читается открытое оглавление выбранной книги…",QString(),0,0,parent);
    wait.setCancelButton(nullptr);
    wait.setWindowModality(Qt::ApplicationModal);
    wait.setMinimumDuration(0);
    wait.show();
    QProcess process;
    process.start(program,args);
    if (!process.waitForStarted(5000)) return {};
    const auto bytes=QJsonDocument(QJsonObject{{"consent","READ_PUBLIC_SOURCE_CATALOG"}}).toJson(QJsonDocument::Compact)+'\n';
    if (process.write(bytes)!=bytes.size()) { process.closeWriteChannel(); process.waitForFinished(30000); return {}; }
    process.closeWriteChannel();
    while (process.state()!=QProcess::NotRunning) {
        process.waitForFinished(100);
        QApplication::processEvents(QEventLoop::ExcludeUserInputEvents);
    }
    const auto output=process.readAllStandardOutput();
    if (process.exitCode()!=0 || process.exitStatus()!=QProcess::NormalExit || output.size()>8*1024*1024) return {};
    return QJsonDocument::fromJson(output).object();
}

QJsonArray choosePublicChapters(QWidget *parent,const QJsonObject &review) {
    const auto rows=review["toc"].toArray();
    const auto missing=review["missing"].toArray();
    if (rows.isEmpty() || rows.size()>5000 || missing.isEmpty()) return {};
    QSet<qint64> eligible;
    for (const auto &value:missing) eligible.insert(value.toInteger());
    QDialog dialog(parent);
    dialog.setObjectName("public_source_review");
    dialog.setWindowTitle("Оглавление источника");
    dialog.resize(860,550);
    auto *layout=new QVBoxLayout(&dialog);
    auto *hint=new QLabel(QString("Глав в оглавлении: %1. Отсутствующих записей: %2. "
        "Выберите до 32 глав. Уже существующие записи не заменяются, даже если текст пуст. "
        "При отказе сайта сбор останавливается; автоматического обхода ограничений нет.")
        .arg(rows.size()).arg(missing.size()));
    hint->setWordWrap(true);
    layout->addWidget(hint);
    auto *table=new QTableWidget(rows.size(),4);
    table->setObjectName("public_source_rows");
    table->setHorizontalHeaderLabels({"Собрать","Номер","Название","Ссылка"});
    table->horizontalHeader()->setSectionResizeMode(2,QHeaderView::Stretch);
    table->horizontalHeader()->setSectionResizeMode(3,QHeaderView::Stretch);
    int selected=0;
    for (int i=0;i<rows.size();++i) {
        const auto row=rows[i].toObject();
        const auto index=row["index"].toInteger(-1);
        auto *check=new QTableWidgetItem;
        const bool available=eligible.contains(index);
        check->setFlags(available?(Qt::ItemIsEnabled|Qt::ItemIsUserCheckable):Qt::NoItemFlags);
        check->setCheckState(available && selected<32?Qt::Checked:Qt::Unchecked);
        if (available && selected<32) ++selected;
        table->setItem(i,0,check);
        const QStringList values{QString::number(index),row["title"].toString(),row["url"].toString()};
        for (int j=0;j<values.size();++j) {
            auto *item=new QTableWidgetItem(values[j]);
            item->setFlags(Qt::ItemIsEnabled|Qt::ItemIsSelectable);
            table->setItem(i,j+1,item);
        }
    }
    layout->addWidget(table,1);
    auto *buttons=new QDialogButtonBox(QDialogButtonBox::Ok|QDialogButtonBox::Cancel);
    buttons->button(QDialogButtonBox::Ok)->setText("Собрать выбранные главы");
    buttons->button(QDialogButtonBox::Ok)->setAutoDefault(false);
    buttons->button(QDialogButtonBox::Cancel)->setDefault(true);
    layout->addWidget(buttons);
    QJsonArray indexes;
    QObject::connect(buttons,&QDialogButtonBox::accepted,&dialog,[&]{
        indexes=QJsonArray{};
        for (int i=0;i<table->rowCount();++i) {
            if (table->item(i,0)->checkState()==Qt::Checked && eligible.contains(rows[i].toObject()["index"].toInteger()))
                indexes.append(rows[i].toObject()["index"]);
        }
        if (indexes.isEmpty() || indexes.size()>32) {
            QMessageBox::warning(&dialog,"Сбор","Выберите от 1 до 32 отсутствующих глав.");
            return;
        }
        dialog.accept();
    });
    QObject::connect(buttons,&QDialogButtonBox::rejected,&dialog,&QDialog::reject);
    return dialog.exec()==QDialog::Accepted?indexes:QJsonArray{};
}
}

bool Window::publicCollectionAvailable(const QJsonObject &source) const {
    return workspaceRegistry_ && !fixtureMode_ && loaded() && fixtureWritable() && supported(source);
}

bool Window::startPublicCollection(const QJsonObject &source,qint64 account,qint64 project,
                                  std::function<void(bool,bool)> done) {
    if (!publicCollectionAvailable(source) || !done || account<=0 || project<=0
        || source["project_id"].toInteger()!=project) return false;
    const auto owners=accounts_->selectionModel()->selectedRows(0);
    if (owners.size()!=1 || owners.front().data(Qt::UserRole).toLongLong()!=account) return false;
    if (QMessageBox::question(this,"Читать открытый источник",
        "Запросить оглавление указанного сайта? Используется обычный HTTPS-запрос без аккаунта, cookies "
        "и обхода ограничений. Собирайте только материалы, которые вам разрешено использовать.",
        QMessageBox::Yes|QMessageBox::No,QMessageBox::No)!=QMessageBox::Yes) return false;
    const QDir root=QFileInfo(backend_.arguments().front()).dir();
    const QStringList scope{root.absolutePath(),QString::number(account),QString::number(project),
        QString::number(source["id"].toInteger())};
    const auto review=readReview(this,backend_.program(),scope);
    const auto fingerprint=review["fingerprint"].toString();
    if (fingerprint.size()!=64 || review["source"].toObject()["id"]!=source["id"]
        || review["source"].toObject()["source_url"]!=source["source_url"]) {
        QMessageBox::warning(this,"Сбор","Оглавление не подтверждено. Проверьте адрес, доступность сайта и совпадение сохранённых глав.");
        return false;
    }
    if (review["missing"].toArray().isEmpty()) {
        QMessageBox::information(this,"Сбор","Все записи оглавления уже существуют. Старые главы не заменяются.");
        return false;
    }
    const auto indexes=choosePublicChapters(this,review);
    if (indexes.isEmpty()) return false;
    auto args=scope;
    args.prepend("--workspace-source-collect");
    const auto request=QJsonDocument(QJsonObject{{"consent","COLLECT_APPROVED_PUBLIC_SOURCE"},
        {"expected",fingerprint},{"indexes",indexes}}).toJson(QJsonDocument::Compact);
    return startOwnedJob(backend_.program(),args,indexes.size(),0,std::move(done),request);
}
