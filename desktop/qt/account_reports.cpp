//! Account-scoped reports from the saved SQLite cache, with no network access.
#include "window.h"
#include <QApplication>
#include <QDialogButtonBox>
#include <QFileDialog>
#include <QFileInfo>
#include <QHeaderView>
#include <QJsonDocument>
#include <QMessageBox>
#include <QProgressDialog>
#include <QSortFilterProxyModel>
#include <QVBoxLayout>

namespace {
qint64 selectedOwner(QTableView *accounts) {
    const auto rows=accounts->selectionModel()->selectedRows(0);
    return rows.size()==1?rows.front().data(Qt::UserRole).toLongLong():0;
}
QStandardItem *reportCell(const QJsonValue &value,const QString &key,bool unknown) {
    auto *item=new QStandardItem;
    if (unknown && (key.startsWith("income_") || key=="views_30d"
        || key=="purchases_30d" || key=="subscriptions_30d")) {
        item->setText("—");
    } else if (key.startsWith("income_")) {
        item->setData(value.toDouble(),Qt::DisplayRole);
    } else {
        item->setData(value.toVariant(),Qt::DisplayRole);
    }
    return item;
}

void showStatistics(QWidget *parent,const QJsonObject &report) {
    QDialog dialog(parent);
    dialog.setWindowTitle("Статистика аккаунта");
    dialog.setObjectName("account_statistics_dialog");
    dialog.resize(1080,620);
    auto *layout=new QVBoxLayout(&dialog);
    auto *notice=new QLabel("Сохранённые данные всех книг аккаунта. Сайт не запрашивается. "
        "Нулевой доход при отсутствии статистики не считается измеренным.");
    notice->setWordWrap(true);
    layout->addWidget(notice);
    const QStringList headers{"Книга","Rulate ID","Сегодня","7 дней","30 дней","За всё время",
        "Просмотры 30д","Покупки 30д","Подписки 30д","API-запросы","Токены","Дней данных","Последняя дата","Синхронизация"};
    const QStringList keys{"title_ru","rulate_book_id","income_today","income_7d","income_30d","income_all",
        "views_30d","purchases_30d","subscriptions_30d","api_requests","api_total_tokens","stat_days",
        "last_stat_date","last_synced_at"};
    auto *model=new QStandardItemModel(&dialog);
    model->setHorizontalHeaderLabels(headers);
    const auto rows=report["rows"].toArray();
    int covered=0;
    double today=0,week=0,month=0,all=0;
    for (const auto &entry:rows) {
        const auto row=entry.toObject();
        const bool unknown=row["stat_days"].toInteger()==0;
        if (!unknown) ++covered;
        today+=row["income_today"].toDouble();
        week+=row["income_7d"].toDouble();
        month+=row["income_30d"].toDouble();
        all+=row["income_all"].toDouble();
        QList<QStandardItem*> cells;
        for (const auto &key:keys) cells.append(reportCell(row[key],key,unknown));
        model->appendRow(cells);
    }
    auto *totals=new QLabel(QString("Книг: %1 · со статистикой: %2\n"
        "Сумма по сохранённым данным: сегодня %3 | 7 дней %4 | 30 дней %5 | всего %6")
        .arg(rows.size()).arg(covered).arg(today,0,'f',2).arg(week,0,'f',2)
        .arg(month,0,'f',2).arg(all,0,'f',2));
    totals->setWordWrap(true);
    layout->addWidget(totals);
    auto *proxy=new QSortFilterProxyModel(&dialog);
    proxy->setSourceModel(model);
    auto *table=new QTableView;
    table->setObjectName("account_statistics_table");
    table->setModel(proxy);
    table->setEditTriggers(QAbstractItemView::NoEditTriggers);
    table->setSelectionBehavior(QAbstractItemView::SelectRows);
    table->setSortingEnabled(true);
    table->sortByColumn(4,Qt::DescendingOrder);
    table->horizontalHeader()->setSectionResizeMode(QHeaderView::Interactive);
    table->setColumnWidth(0,300);
    layout->addWidget(table,1);
    auto *buttons=new QDialogButtonBox(QDialogButtonBox::Close);
    QObject::connect(buttons,&QDialogButtonBox::rejected,&dialog,&QDialog::reject);
    layout->addWidget(buttons);
    dialog.exec();
}
}

QJsonObject Window::accountReport(qint64 account,const QString &kind,const QString &path) {
    if (!workspaceRegistry_ || !loaded() || !collectionIdle() || account<=0
        || selectedOwner(accounts_)!=account || !projects_->isEnabled()) return {};
    QStringList args{"--account-report",backend_.arguments().front(),QString::number(account),kind};
    if (!path.isEmpty()) args.append(path);
    collectionActive_=true;
    updateCounters();
    QProgressDialog progress("Чтение локальной библиотеки…",QString(),0,0,this);
    progress.setCancelButton(nullptr);
    progress.setWindowModality(Qt::ApplicationModal);
    progress.setMinimumDuration(0);
    progress.show();
    QProcess process;
    process.start(backend_.program(),args);
    bool ok=process.waitForStarted(5000);
    while (ok && process.state()!=QProcess::NotRunning) {
        process.waitForFinished(100);
        QApplication::processEvents(QEventLoop::ExcludeUserInputEvents);
    }
    const auto bytes=process.readAllStandardOutput();
    const auto doc=bytes.size()<=64*1024*1024?QJsonDocument::fromJson(bytes):QJsonDocument{};
    const auto value=doc.object();
    ok=ok && process.exitCode()==0 && process.exitStatus()==QProcess::NormalExit
        && bytes.size()<=64*1024*1024 && value["account_id"].toInteger()==account;
    collectionActive_=false;
    updateCounters();
    progress.close();
    if (!ok) {
        const auto detail=QString::fromUtf8(process.readAllStandardError()).simplified().left(500);
        QMessageBox::warning(this,"Отчёт",QString("Не удалось сформировать отчёт. Проверьте базу и путь сохранения.\nКод: %1. %2").arg(process.exitCode()).arg(detail));
        return {};
    }
    return value;
}

void Window::openAccountStatistics() {
    if (!buttons_.value("statistics_button")->isEnabled()) return;
    const auto report=accountReport(selectedOwner(accounts_),"stats");
    if (report["rows"].isArray()) showStatistics(this,report);
}

void Window::exportAccountMetadata() {
    if (!buttons_.value("export_account_metadata_button")->isEnabled()) return;
    const auto account=selectedOwner(accounts_);
    QFileDialog destination(this,"Экспорт всех книг аккаунта");
    destination.setObjectName("account_metadata_destination");
    destination.setOption(QFileDialog::DontUseNativeDialog);
    destination.setAcceptMode(QFileDialog::AcceptSave);
    destination.setFileMode(QFileDialog::AnyFile);
    destination.setNameFilter("JSON (*.json)");
    destination.setDefaultSuffix("json");
    destination.selectFile(QString("rulate-account-%1.json").arg(account));
    if (destination.exec()!=QDialog::Accepted || destination.selectedFiles().size()!=1) return;
    const auto path=destination.selectedFiles().front();
    const auto report=accountReport(account,"export",path);
    if (report["status"]!="EXPORTED") return;
    if (!QFileInfo(path).isFile() || QFileInfo(path).size()<=0) {
        QMessageBox::warning(this,"Экспорт метаданных","Файл не найден по выбранному пути.");
        return;
    }
    QMessageBox::information(this,"Экспорт метаданных",
        QString("Книг: %1\nГлав: %2\nНеполных оглавлений: %3\n%4")
        .arg(report["book_count"].toInteger()).arg(report["exported_chapter_count"].toInteger())
        .arg(report["books_with_incomplete_toc"].toInteger()).arg(path));
}
