//! Review and save the original per-account advertising policy without network calls.
#include "window.h"
#include <QApplication>
#include <QComboBox>
#include <QDialogButtonBox>
#include <QDir>
#include <QFileInfo>
#include <QFormLayout>
#include <QHeaderView>
#include <QJsonDocument>
#include <QMessageBox>
#include <QProgressDialog>
#include <QSpinBox>
#include <QTableWidget>
#include <QVBoxLayout>

namespace {
QJsonObject exchange(QWidget *parent,const QString &program,const QStringList &args,const QJsonObject &request) {
    QProgressDialog wait("Локальная обработка рекламного пула…",QString(),0,0,parent);
    wait.setCancelButton(nullptr);
    wait.setWindowModality(Qt::ApplicationModal);
    wait.setMinimumDuration(0);
    wait.show();
    QProcess process;
    process.start(program,args);
    if (!process.waitForStarted(5000)) return {};
    const auto payload=QJsonDocument(request).toJson(QJsonDocument::Compact)+'\n';
    if (process.write(payload)!=payload.size()) { process.closeWriteChannel(); process.waitForFinished(-1); return {}; }
    process.closeWriteChannel();
    while (process.state()!=QProcess::NotRunning) {
        process.waitForFinished(100);
        QApplication::processEvents(QEventLoop::ExcludeUserInputEvents);
    }
    const auto bytes=process.readAllStandardOutput();
    if (process.exitStatus()!=QProcess::NormalExit || process.exitCode()!=0 || bytes.size()>8*1024*1024) return {};
    return QJsonDocument::fromJson(bytes).object();
}

bool flag(const QJsonValue &value) { return value.isBool()?value.toBool():value.toInteger()!=0; }

QJsonArray scopedRows(const QJsonArray &all,qint64 project) {
    if (project==0) return all;
    QJsonArray rows;
    for (const auto &value:all)
        if (value.toObject()["id"].toInteger()==project) rows.append(value);
    return rows.size()==1?rows:QJsonArray{};
}

QJsonObject buildPatch(qint64 project,const QString &mode,int minimum,const QJsonArray &changes) {
    if (project>0) return {{"projects",changes}};
    return {{"mode",mode},{"minimum",minimum},{"projects",changes}};
}

QJsonObject edit(QWidget *parent,const QJsonObject &snapshot,qint64 project) {
    const auto settings=snapshot["settings"].toObject();
    const auto rows=scopedRows(snapshot["projects"].toArray(),project);
    if (project>0 && rows.size()!=1) return {};
    QDialog dialog(parent);
    dialog.setObjectName("rulate_ad_settings");
    dialog.setWindowTitle(project>0?"Настройки рекламы книги":"Рекламный пул аккаунта Rulate");
    dialog.resize(970,610);
    auto *layout=new QVBoxLayout(&dialog);
    auto *form=new QFormLayout;
    auto *mode=new QComboBox;
    mode->setObjectName("ad_pool_mode");
    mode->addItem("Все подходящие книги","all");
    mode->addItem("Только новые книги","new");
    mode->setCurrentIndex(mode->findData(settings["ads_pool_mode"].toString()));
    auto *minimum=new QSpinBox;
    minimum->setObjectName("ad_pool_minimum");
    minimum->setRange(0,2147483647);
    minimum->setValue(settings["ads_new_min_book_id"].toInteger());
    form->addRow("Режим:",mode);
    form->addRow("Минимальный ID новой книги:",minimum);
    mode->setEnabled(project==0);
    minimum->setEnabled(project==0 && mode->currentData()=="new");
    QObject::connect(mode,&QComboBox::currentIndexChanged,&dialog,[=]{minimum->setEnabled(project==0 && mode->currentData()=="new");});
    layout->addLayout(form);
    auto *table=new QTableWidget(rows.size(),6);
    table->setObjectName("ad_pool_projects");
    table->setHorizontalHeaderLabels({"ID книги","Название","Рекламное название","Исключена","Новая","Искл. из новых"});
    table->horizontalHeader()->setSectionResizeMode(1,QHeaderView::Stretch);
    table->horizontalHeader()->setSectionResizeMode(2,QHeaderView::Stretch);
    const QStringList keys{"ads_excluded","ads_is_new","ads_new_excluded"};
    for (int i=0;i<rows.size();++i) {
        const auto row=rows.at(i).toObject();
        auto *id=new QTableWidgetItem(QString::number(row["rulate_book_id"].toInteger()));
        id->setFlags(Qt::ItemIsEnabled|Qt::ItemIsSelectable);
        auto *title=new QTableWidgetItem(row["title_ru"].toString());
        title->setFlags(Qt::ItemIsEnabled|Qt::ItemIsSelectable);
        table->setItem(i,0,id);
        table->setItem(i,1,title);
        table->setItem(i,2,new QTableWidgetItem(row["ad_title"].toString()));
        for (int j=0;j<keys.size();++j) {
            auto *item=new QTableWidgetItem;
            item->setFlags(Qt::ItemIsEnabled|Qt::ItemIsUserCheckable|Qt::ItemIsSelectable);
            item->setCheckState(flag(row[keys[j]])?Qt::Checked:Qt::Unchecked);
            table->setItem(i,3+j,item);
        }
    }
    layout->addWidget(table,1);
    auto *hint=new QLabel((project>0?QString("Настройки пула аккаунта не изменяются. "):QString())+
        "Изменения сохраняются только локально. Устаревшие рекламные размещения помечаются для обновления. Сами главы на сайте не изменяются.");
    hint->setWordWrap(true);
    layout->addWidget(hint);
    auto *buttons=new QDialogButtonBox(QDialogButtonBox::Save|QDialogButtonBox::Cancel);
    buttons->button(QDialogButtonBox::Save)->setAutoDefault(false);
    buttons->button(QDialogButtonBox::Cancel)->setDefault(true);
    layout->addWidget(buttons);
    QObject::connect(buttons,&QDialogButtonBox::accepted,&dialog,&QDialog::accept);
    QObject::connect(buttons,&QDialogButtonBox::rejected,&dialog,&QDialog::reject);
    if (dialog.exec()!=QDialog::Accepted || mode->currentIndex()<0) return {};
    QJsonArray changes;
    for (int i=0;i<rows.size();++i) {
        const auto old=rows.at(i).toObject();
        QJsonObject patch{{"id",old["id"]}};
        const auto title=table->item(i,2)->text().trimmed();
        if (title!=old["ad_title"].toString()) patch["ad_title"]=title;
        for (int j=0;j<keys.size();++j) {
            const bool checked=table->item(i,3+j)->checkState()==Qt::Checked;
            if (checked!=flag(old[keys[j]])) patch[keys[j]]=checked;
        }
        if (patch.size()>1) changes.append(patch);
    }
    return buildPatch(project,mode->currentData().toString(),minimum->value(),changes);
}
}

void Window::openWorkspaceAdSettings() {
    const auto owners=accounts_->selectionModel()->selectedRows(0);
    if (owners.size()!=1) return;
    editWorkspaceAdSettings(owners.front().data(Qt::UserRole).toLongLong(),0,this);
}

bool Window::editWorkspaceAdSettings(qint64 account,qint64 project,QWidget *parent) {
    const auto admitted=[&] {
        if (!workspaceRegistry_ || !loaded() || !fixtureWritable() || account<=0 || project<0)
            return false;
        const auto owners=accounts_->selectionModel()->selectedRows(0);
        return owners.size()==1 && owners.front().data(Qt::UserRole).toLongLong()==account;
    };
    if (!admitted()) return false;
    const QDir root=QFileInfo(backend_.arguments().front()).dir();
    const QStringList args{"--rulate-ad-settings",root.absolutePath(),QString::number(account)};
    const auto snapshot=exchange(parent,backend_.program(),args,{{"action","read"}});
    if (snapshot["fingerprint"].toString().size()!=64 || snapshot["account"].toInteger()!=account ||
        !snapshot["projects"].isArray() || !snapshot["settings"].isObject() ||
        (project>0 && scopedRows(snapshot["projects"].toArray(),project).size()!=1)) {
        QMessageBox::warning(parent,"Реклама","Не удалось прочитать настройки выбранной книги или аккаунта.");
        return false;
    }
    const auto patch=edit(parent,snapshot,project);
    if (patch.isEmpty() || !admitted()) return false;
    if (project>0 && patch["projects"].toArray().isEmpty()) return false;
    registryOperation_="ad_settings";
    updateRegistryActions();
    const auto result=exchange(parent,backend_.program(),args,{{"action","save"},{"consent","SAVE_LOCAL_AD_SETTINGS"},
        {"expected",snapshot["fingerprint"]},{"patch",patch}});
    registryOperation_.clear();
    updateRegistryActions();
    if (result["status"]!="SAVED" || result["account"].toInteger()!=account) {
        status_->setText("Настройки рекламы не подтверждены. Перечитайте текущий пул.");
        QMessageBox::warning(parent,"Реклама","Сохранение не подтверждено. Перечитайте настройки и проверьте результат.");
        return false;
    }
    const auto changes=result["result"].toObject();
    status_->setText(QString("Рекламный пул сохранён. Изменено книг: %1. К обновлению: %2.")
        .arg(changes["changed_projects"].toInteger()).arg(changes["marked_regen"].toInteger()));
    return true;
}

bool runAdSettingsScopeTest() {
    const QJsonArray all{QJsonObject{{"id",1},{"ad_title","A"}},QJsonObject{{"id",2},{"ad_title","B"}}};
    const auto selected=scopedRows(all,2);
    const QJsonArray change{QJsonObject{{"id",2},{"ad_title","Updated"},{"ads_excluded",true}}};
    const auto single=buildPatch(2,"new",123,change);
    const auto account=buildPatch(0,"new",123,change);
    return scopedRows(all,0)==all && selected.size()==1 &&
        selected.first().toObject()["id"].toInteger()==2 &&
        scopedRows(all,3).isEmpty() && scopedRows(QJsonArray{all[0],all[0]},1).isEmpty() &&
        single.size()==1 && single["projects"]==QJsonValue(change) &&
        account["mode"]=="new" && account["minimum"].toInteger()==123;
}
