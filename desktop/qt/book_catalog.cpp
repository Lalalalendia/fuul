//! Native Books tab backed by the existing Rust portfolio, no catalog database copies.
#include "window.h"
#include "adaptive_flow.h"
#include "project_card.h"
#include <QAbstractTableModel>
#include <QApplication>
#include <QComboBox>
#include <QDialogButtonBox>
#include <QElapsedTimer>
#include <QFileDialog>
#include <QFileInfo>
#include <QFormLayout>
#include <QHeaderView>
#include <QJsonDocument>
#include <QLineEdit>
#include <QMessageBox>
#include <QProgressDialog>
#include <QSortFilterProxyModel>
#include <QTableWidget>
#include <QVBoxLayout>

namespace {
const QStringList keys{"title","cn_title","funnel_label","next_action","toc_count","collected",
    "translated","rulate_in_db","boosty_posts","account","boosty_account","origin"};
const QStringList headers{"Книга","Оригинал","Отбор","Следующее действие","Оглавление","Собрано",
    "Переведено","Rulate в базе","Boosty: посты","Rulate-аккаунт","Boosty-аккаунт","Данные"};

class CatalogModel final : public QAbstractTableModel {
public:
    using QAbstractTableModel::QAbstractTableModel;
    int rowCount(const QModelIndex &parent={}) const override { return parent.isValid()?0:rows_.size(); }
    int columnCount(const QModelIndex &parent={}) const override { return parent.isValid()?0:keys.size(); }
    QVariant headerData(int section,Qt::Orientation orientation,int role) const override {
        if (role==Qt::DisplayRole && orientation==Qt::Horizontal && section>=0 && section<headers.size())
            return headers.at(section);
        return {};
    }
    QVariant data(const QModelIndex &index,int role) const override {
        if (!index.isValid() || index.row()<0 || index.row()>=rows_.size()
            || index.column()<0 || index.column()>=keys.size()) return {};
        const auto row=rows_.at(index.row()).toObject();
        if (role==Qt::UserRole) return QVariant::fromValue(row);
        if (role==Qt::DisplayRole) return row[keys.at(index.column())].toVariant();
        if (role==Qt::ToolTipRole)
            return row["title"].toString()+"\n"+row["source_url"].toString()+
                (row["needs_review"].toBool()?"\nТребуется сверка связей.":"");
        return {};
    }
    void reset(QJsonArray rows) { beginResetModel(); rows_=std::move(rows); endResetModel(); }
private:
    QJsonArray rows_;
};

class CatalogFilter final : public QSortFilterProxyModel {
public:
    using QSortFilterProxyModel::QSortFilterProxyModel;
    void change(const QString &query,const QString &stage) {
        query_=query.trimmed(); stage_=stage; invalidateFilter();
    }
protected:
    bool filterAcceptsRow(int sourceRow,const QModelIndex &parent) const override {
        const auto row=sourceModel()->index(sourceRow,0,parent).data(Qt::UserRole).toJsonObject();
        if (stage_!="all" && row["funnel_stage"].toString()!=stage_) return false;
        if (query_.isEmpty()) return true;
        for (const auto &key:QStringList{"title","cn_title","account","boosty_account","source_url",
            "origin","rulate_id","next_action","funnel_label"})
            if (row[key].toVariant().toString().contains(query_,Qt::CaseInsensitive)) return true;
        return false;
    }
private:
    QString query_,stage_="all";
};

QJsonObject identity(const QJsonObject &row) {
    QJsonObject result;
    for (const auto &key:QStringList{"key","project_id","china_book_id","catalog","catalog_db_path",
        "catalog_created_at","catalog_cn_title","rulate_id"}) result.insert(key,row[key]);
    return result;
}

void showDetails(QWidget *parent,const QJsonObject &result) {
    const auto book=result["book"].toObject();
    QDialog dialog(parent);
    dialog.setObjectName("book_catalog_details");
    dialog.setWindowTitle("Оригинал");
    dialog.resize(850,580);
    auto *layout=new QVBoxLayout(&dialog);
    auto *info=new QLabel(QString("%1\n%2\n%3\nГлав: %4\nRulate: %5")
        .arg(book["ru_title"].toString(),book["cn_title"].toString(),book["en_title"].toString())
        .arg(book["chapter_count"].toInteger()).arg(book["rulate_url"].toString()));
    info->setTextFormat(Qt::PlainText);
    info->setWordWrap(true);
    layout->addWidget(info);
    QStringList tags, sources;
    for (const auto &entry:book["tags"].toArray()) tags.append(entry.toObject()["raw_value"].toString());
    for (const auto &entry:book["sources"].toArray()) sources.append(entry.toObject()["book_url"].toString());
    auto *meta=new QLabel("Источники: "+sources.join("; ")+"\nТеги: "+tags.join(", "));
    meta->setTextFormat(Qt::PlainText);
    meta->setWordWrap(true);
    meta->setTextInteractionFlags(Qt::TextSelectableByMouse);
    layout->addWidget(meta);
    const auto toc=book["toc"].toArray();
    layout->addWidget(new QLabel(QString("Показано %1 строк оглавления (до 300). Полное оглавление — в экспорте JSON.").arg(toc.size())));
    auto *table=new QTableWidget(toc.size(),3);
    table->setEditTriggers(QAbstractItemView::NoEditTriggers);
    table->setHorizontalHeaderLabels({"№","Глава","URL"});
    table->horizontalHeader()->setSectionResizeMode(1,QHeaderView::Stretch);
    for (int i=0;i<toc.size();++i) {
        const auto row=toc.at(i).toObject();
        table->setItem(i,0,new QTableWidgetItem(QString::number(row["chapter_index"].toInteger())));
        table->setItem(i,1,new QTableWidgetItem(row["chapter_title"].toString()));
        table->setItem(i,2,new QTableWidgetItem(row["chapter_url"].toString()));
    }
    layout->addWidget(table,1);
    auto *buttons=new QDialogButtonBox(QDialogButtonBox::Close);
    QObject::connect(buttons,&QDialogButtonBox::rejected,&dialog,&QDialog::reject);
    layout->addWidget(buttons);
    dialog.exec();
}
}

QWidget *Window::buildBookCatalog() {
    auto *page=new QWidget;
    page->setObjectName("book_catalog_page");
    auto *layout=new QVBoxLayout(page);
    auto *toolbar=new AdaptiveFlow;
    catalogSearch_=new QLineEdit;
    catalogSearch_->setObjectName("book_catalog_search");
    catalogSearch_->setPlaceholderText("Книга, оригинал, аккаунт, источник");
    catalogSearch_->setMinimumWidth(140);
    catalogStage_=new QComboBox;
    catalogStage_->setObjectName("book_catalog_stage");
    for (const auto &entry:QList<QPair<QString,QString>>{{"Все книги","all"},{"Найдена","found"},
        {"Отобрана","selected"},{"Активная","active"},{"Не наша","excluded"},{"Отложена","paused"}})
        catalogStage_->addItem(entry.first,entry.second);
    toolbar->addWidget(catalogSearch_);
    toolbar->addWidget(catalogStage_);
    const auto make=[&](const QString &id,const QString &label) {
        auto *button=new QPushButton(label);
        button->setObjectName(id);
        button->setEnabled(false);
        toolbar->addWidget(button);
        return button;
    };
    catalogRefresh_=make("book_catalog_refresh","Обновить");
    catalogExternal_=make("book_catalog_external","Выбрать БД China Manager…");
    catalogClear_=make("book_catalog_clear","Отключить БД");
    catalogOpen_=make("book_catalog_open","Открыть проект");
    catalogDetails_=make("book_catalog_original","Оригинал");
    catalogExport_=make("book_catalog_export","Экспорт JSON");
    catalogChangeStage_=make("book_catalog_change_stage","Изменить этап…");
    catalogBind_=make("book_catalog_bind","Привязать к Rulate…");
    catalogToc_=make("book_catalog_attach_toc","Подключить оглавление…");
    catalogAccount_=make("book_catalog_account","Аккаунт доступа…");
    layout->addLayout(toolbar);
    catalogStatus_=new QLabel("Локальный каталог Full Cycle App и China Manager.");
    catalogStatus_->setObjectName("book_catalog_status");
    catalogStatus_->setTextFormat(Qt::PlainText);
    catalogStatus_->setWordWrap(true);
    layout->addWidget(catalogStatus_);
    catalogTable_=new QTableView;
    catalogTable_->setObjectName("book_catalog_table");
    auto *model=new CatalogModel(catalogTable_);
    auto *filter=new CatalogFilter(catalogTable_);
    filter->setSourceModel(model);
    catalogTable_->setModel(filter);
    catalogTable_->setSelectionMode(QAbstractItemView::ExtendedSelection);
    catalogTable_->setSelectionBehavior(QAbstractItemView::SelectRows);
    catalogTable_->setEditTriggers(QAbstractItemView::NoEditTriggers);
    catalogTable_->setAlternatingRowColors(true);
    catalogTable_->setWordWrap(false);
    catalogTable_->horizontalHeader()->setSectionResizeMode(QHeaderView::Interactive);
    catalogTable_->horizontalHeader()->setMaximumSectionSize(640);
    catalogTable_->setColumnWidth(0,270);
    catalogTable_->setColumnWidth(1,210);
    catalogTable_->setColumnWidth(3,180);
    catalogTable_->setSortingEnabled(true);
    catalogTable_->sortByColumn(0,Qt::AscendingOrder);
    layout->addWidget(catalogTable_,1);
    const auto refilter=[this,filter]{
        filter->change(catalogSearch_->text(),catalogStage_->currentData().toString());
        updateBookCatalogActions();
    };
    connect(catalogSearch_,&QLineEdit::textChanged,this,refilter);
    connect(catalogStage_,&QComboBox::currentIndexChanged,this,refilter);
    connect(catalogTable_->selectionModel(),&QItemSelectionModel::selectionChanged,this,[this]{updateBookCatalogActions();});
    connect(catalogRefresh_,&QPushButton::clicked,this,&Window::refreshBookCatalog);
    connect(catalogExternal_,&QPushButton::clicked,this,[this]{
        const auto path=QFileDialog::getOpenFileName(this,"Выбрать базу China Manager",{},"SQLite (*.db *.sqlite *.sqlite3);;Все файлы (*)");
        if (path.isEmpty()) return;
        catalogExternalPath_=QFileInfo(path).canonicalFilePath();
        refreshBookCatalog();
    });
    connect(catalogClear_,&QPushButton::clicked,this,[this]{catalogExternalPath_.clear();refreshBookCatalog();});
    connect(catalogOpen_,&QPushButton::clicked,this,&Window::openCatalogProject);
    connect(catalogDetails_,&QPushButton::clicked,this,&Window::showCatalogDetails);
    connect(catalogExport_,&QPushButton::clicked,this,&Window::exportBookCatalog);
    connect(catalogChangeStage_,&QPushButton::clicked,this,&Window::changeCatalogStage);
    connect(catalogBind_,&QPushButton::clicked,this,&Window::bindCatalogOriginal);
    connect(catalogToc_,&QPushButton::clicked,this,&Window::attachCatalogToc);
    connect(catalogAccount_,&QPushButton::clicked,this,&Window::changeCatalogAccount);
    connect(catalogTable_,&QTableView::doubleClicked,this,[this](const QModelIndex &){
        if (catalogOpen_->isEnabled()) openCatalogProject();
        else if (catalogDetails_->isEnabled()) showCatalogDetails();
    });
    connect(tabs_,&QTabWidget::currentChanged,this,[this](int index){
        if (index==0 && workspaceRegistry_ && loaded() && collectionIdle()) refreshBookCatalog();
    });
    return page;
}

QJsonArray Window::catalogSelection() const {
    QJsonArray rows;
    for (const auto &index:catalogTable_->selectionModel()->selectedRows(0))
        rows.append(identity(index.data(Qt::UserRole).toJsonObject()));
    return rows;
}

void Window::updateBookCatalogActions() {
    if (!catalogTable_) return;
    const bool ready=workspaceRegistry_ && loaded() && collectionIdle();
    const auto rows=catalogSelection();
    const auto row=rows.size()==1?rows.at(0).toObject():QJsonObject{};
    catalogRefresh_->setEnabled(ready);
    catalogExternal_->setEnabled(ready);
    catalogClear_->setEnabled(ready && !catalogExternalPath_.isEmpty());
    catalogDetails_->setEnabled(ready && catalogLoaded_ && row["china_book_id"].toInteger()>0);
    catalogOpen_->setEnabled(ready && catalogLoaded_ && row["project_id"].toInteger()>0);
    catalogExport_->setEnabled(ready && catalogLoaded_);
    catalogChangeStage_->setEnabled(ready && catalogLoaded_ && fixtureWritable() && projects_->isEnabled()
        && !rows.isEmpty() && rows.size()<=512);
    catalogBind_->setEnabled(ready && catalogLoaded_ && fixtureWritable() && projects_->isEnabled()
        && row["china_book_id"].toInteger()>0);
    catalogToc_->setEnabled(catalogBind_->isEnabled() && row["project_id"].toInteger()>0
        && (row["catalog"]=="standalone" || row["catalog"]=="external"));
    catalogAccount_->setEnabled(ready && catalogLoaded_ && fixtureWritable() && projects_->isEnabled()
        && rows.size()==1 && row["project_id"].toInteger()>0 && row["rulate_id"].toInteger()>0
        && !catalogTable_->selectionModel()->selectedRows(0).front().data(Qt::UserRole).toJsonObject()["needs_review"].toBool());
    if (ready && tabs_->currentIndex()==0 && !catalogAttempted_) {
        catalogAttempted_=true;
        QTimer::singleShot(0,this,[this]{
            if (tabs_->currentIndex()==0 && loaded() && collectionIdle()) refreshBookCatalog();
            else catalogAttempted_=false;
        });
    }
}

QJsonObject Window::catalogRequest(const QJsonObject &request) {
    if (!workspaceRegistry_ || !loaded() || !collectionIdle()) return {};
    const auto bytes=QJsonDocument(request).toJson(QJsonDocument::Compact)+'\n';
    if (bytes.size()>4194304) return {};
    const bool exporting=request["op"]=="export";
    QStringList args{"--book-catalog",backend_.arguments().front()};
    if (!catalogExternalPath_.isEmpty()) args.append(catalogExternalPath_);
    collectionActive_=true;
    updateCounters();
    QProgressDialog wait("Чтение локального каталога…",QString(),0,0,this);
    wait.setCancelButton(nullptr);
    wait.setWindowModality(Qt::ApplicationModal);
    wait.setMinimumDuration(0);
    wait.show();
    QProcess process;
    process.start(backend_.program(),args);
    bool ok=process.waitForStarted(5000) && process.write(bytes)==bytes.size();
    process.closeWriteChannel();
    QByteArray output;
    QElapsedTimer elapsed;
    elapsed.start();
    while (process.state()!=QProcess::NotRunning) {
        process.waitForFinished(100);
        output+=process.readAllStandardOutput();
        process.readAllStandardError();
        if (output.size()>64*1024*1024) { ok=false; output.clear(); }
        if (!exporting && (!ok || elapsed.elapsed()>60000)) { ok=false; process.kill(); process.waitForFinished(-1); }
        QApplication::processEvents(QEventLoop::ExcludeUserInputEvents);
    }
    output+=process.readAllStandardOutput();
    const auto result=ok && process.exitCode()==0 && process.exitStatus()==QProcess::NormalExit
        && output.size()<=64*1024*1024?QJsonDocument::fromJson(output).object():QJsonObject{};
    collectionActive_=false;
    wait.close();
    updateCounters();
    return result;
}

void Window::refreshBookCatalog() {
    if (!workspaceRegistry_ || !loaded() || !collectionIdle()) return;
    catalogAttempted_=true;
    catalogLoaded_=false;
    auto *proxy=static_cast<CatalogFilter*>(catalogTable_->model());
    auto *model=static_cast<CatalogModel*>(proxy->sourceModel());
    model->reset({});
    const auto result=catalogRequest({{"op","portfolio"}});
    if (!result["books"].isArray()) {
        catalogStatus_->setText("Каталог не прочитан. Проверьте выбранную БД; прежние данные не изменены.");
    } else {
        model->reset(result["books"].toArray());
        catalogLoaded_=true;
        QStringList warnings;
        for (const auto &w:result["warnings"].toArray()) warnings.append(w.toString());
        catalogStatus_->setText(QString("Оригиналов: %1 · проектов: %2 · связей: %3 · спорных: %4\n%5")
            .arg(result["china_count"].toInteger()).arg(result["project_count"].toInteger())
            .arg(result["linked_count"].toInteger()).arg(result["ambiguous_count"].toInteger())
            .arg(warnings.join(" ")));
    }
    updateBookCatalogActions();
}

void Window::showCatalogDetails() {
    if (!catalogDetails_->isEnabled()) return;
    const auto selected=catalogSelection();
    if (selected.size()!=1) return;
    const auto result=catalogRequest({{"op","details"},{"selection",selected.at(0)}});
    if (result["key"]!=selected.at(0).toObject()["key"] || !result["book"].isObject()) {
        QMessageBox::warning(this,"Оригинал","Книга недоступна или её идентификатор изменился. Обновите каталог.");
        return;
    }
    showDetails(this,result);
}

void Window::openCatalogProject() {
    if (!catalogOpen_->isEnabled()) return;
    const auto selected=catalogSelection();
    if (selected.size()!=1) return;
    const auto result=catalogRequest({{"op","project"},{"selection",selected.at(0)}});
    const auto project=result["project_id"].toInteger();
    const auto account=result["account_id"].toInteger(-1);
    if (project<=0 || account<0 || project!=selected.at(0).toObject()["project_id"].toInteger()) return;
    for (int i=0;i<accountModel_->rowCount();++i) {
        if (accountModel_->index(i,0).data(Qt::UserRole).toLongLong()!=account) continue;
        tabs_->setCurrentIndex(1);
        accounts_->selectRow(i);
        const auto state=result["lifecycle_status"].toString();
        if (state=="archive") archive_->setChecked(true);
        else if (state=="completed") completed_->setChecked(true);
        else active_->setChecked(true);
        QElapsedTimer elapsed;
        elapsed.start();
        while (!loaded() && !failed() && elapsed.elapsed()<10000)
            QApplication::processEvents(QEventLoop::ExcludeUserInputEvents,50);
        if (!loaded() || !collectionIdle()) return;
        ProjectCard card(backend_.program(),backend_.arguments().front(),account,project,this);
        card.exec();
        return;
    }
    QMessageBox::warning(this,"Проект","Аккаунт проекта изменился. Обновите список аккаунтов.");
}

void Window::exportBookCatalog() {
    if (!catalogExport_->isEnabled()) return;
    const auto rows=catalogSelection();
    const bool all=rows.isEmpty();
    if (all && QMessageBox::question(this,"Экспорт каталога","Экспортировать все книги, включая скрытые фильтром?",
        QMessageBox::Yes|QMessageBox::No,QMessageBox::No)!=QMessageBox::Yes) return;
    QFileDialog destination(this,"Экспорт каталога книг");
    destination.setObjectName("book_catalog_destination");
    destination.setOption(QFileDialog::DontUseNativeDialog);
    destination.setAcceptMode(QFileDialog::AcceptSave);
    destination.setFileMode(QFileDialog::AnyFile);
    destination.setNameFilter("JSON (*.json)");
    destination.setDefaultSuffix("json");
    destination.selectFile("fuul-books.json");
    if (destination.exec()!=QDialog::Accepted || destination.selectedFiles().size()!=1) return;
    const auto path=destination.selectedFiles().front();
    const auto result=catalogRequest({{"op","export"},{"target",path},
        {"selection",all?QJsonValue(QJsonValue::Null):QJsonValue(rows)}});
    if (result["status"]!="EXPORTED" || result["count"].toInteger(-1)<0
        || (!all && result["count"].toInteger()!=rows.size())) {
        QMessageBox::warning(this,"Экспорт","Экспорт не подтверждён. Проверьте путь и обновите каталог.");
        return;
    }
    QMessageBox::information(this,"Экспорт",QString("Книг: %1\n%2").arg(result["count"].toInteger()).arg(path));
}

void Window::changeCatalogStage() {
    if (!catalogChangeStage_->isEnabled()) return;
    QJsonArray rows;
    for (const auto &index:catalogTable_->selectionModel()->selectedRows(0)) {
        const auto row=index.data(Qt::UserRole).toJsonObject();
        auto selected=identity(row);
        selected["funnel_explicit"]=row["funnel_explicit"];
        selected["lifecycle_status"]=row["lifecycle_status"];
        rows.append(selected);
    }
    if (rows.isEmpty() || rows.size()>512) return;
    QDialog dialog(this);
    dialog.setObjectName("book_catalog_change_stage_dialog");
    dialog.setWindowTitle("Этап отбора книг");
    auto *layout=new QVBoxLayout(&dialog);
    auto *hint=new QLabel(QString("Книг: %1. При выборе этапа «Активная» существующие проекты активируются, "
        "при остальных этапах — архивируются, как в прежней версии. Переводы не удаляются. "
        "Перед изменением создаётся одна резервная копия projects.sqlite3.").arg(rows.size()));
    hint->setWordWrap(true);
    layout->addWidget(hint);
    auto *stage=new QComboBox;
    stage->setObjectName("book_catalog_new_stage");
    for (int i=1;i<catalogStage_->count();++i)
        stage->addItem(catalogStage_->itemText(i),catalogStage_->itemData(i));
    layout->addWidget(stage);
    auto *buttons=new QDialogButtonBox(QDialogButtonBox::Ok|QDialogButtonBox::Cancel);
    buttons->button(QDialogButtonBox::Ok)->setText("Сохранить");
    buttons->button(QDialogButtonBox::Ok)->setAutoDefault(false);
    buttons->button(QDialogButtonBox::Cancel)->setDefault(true);
    connect(buttons,&QDialogButtonBox::accepted,&dialog,&QDialog::accept);
    connect(buttons,&QDialogButtonBox::rejected,&dialog,&QDialog::reject);
    layout->addWidget(buttons);
    if (dialog.exec()!=QDialog::Accepted) return;
    const QJsonObject request{{"op","catalog_stage"},{"consent","SET_BOOK_FUNNEL_STAGE"},
        {"stage",stage->currentData().toString()},{"external",catalogExternalPath_},{"selection",rows}};
    if (QJsonDocument(request).toJson(QJsonDocument::Compact).size()>250000) {
        QMessageBox::warning(this,"Каталог","Слишком большая выборка. Выберите меньше книг.");
        return;
    }
    submitRegistry(request);
}

void Window::bindCatalogOriginal() {
    if (!catalogBind_->isEnabled()) return;
    const auto selected=catalogSelection();
    if (selected.size()!=1) return;
    const auto row=selected.at(0).toObject();
    QDialog dialog(this);
    dialog.setObjectName("book_catalog_bind_dialog");
    dialog.setWindowTitle("Привязать оригинал к Rulate");
    auto *layout=new QFormLayout(&dialog);
    auto *notice=new QLabel("Выберите владельца и точную ссылку на книгу. Привязка локальная: "
        "владение на сайте не проверяется. Существующие переводы, источники и аккаунты не меняются.");
    notice->setWordWrap(true);
    layout->addRow(notice);
    auto *owner=new QComboBox;
    owner->setObjectName("book_catalog_bind_owner");
    owner->addItem("Выберите аккаунт",QVariant{});
    for (int i=0;i<accountModel_->rowCount();++i) {
        const auto id=accountModel_->index(i,0).data(Qt::UserRole).toLongLong();
        if (id<=0) continue;
        owner->addItem(QString("%1 (#%2)").arg(accountModel_->index(i,1).data().toString()).arg(id),id);
    }
    layout->addRow("Аккаунт:",owner);
    auto *url=new QLineEdit;
    url->setObjectName("book_catalog_bind_url");
    url->setPlaceholderText("https://tl.rulate.ru/book/123");
    url->setMaxLength(2048);
    if (row["rulate_id"].toInteger()>0)
        url->setText(QString("https://tl.rulate.ru/book/%1").arg(row["rulate_id"].toInteger()));
    layout->addRow("Книга Rulate:",url);
    auto *create=new QCheckBox("Создать новый локальный проект, если книга ещё не зарегистрирована");
    create->setObjectName("book_catalog_bind_create");
    layout->addRow(create);
    auto *buttons=new QDialogButtonBox(QDialogButtonBox::Ok|QDialogButtonBox::Cancel);
    buttons->button(QDialogButtonBox::Ok)->setText("Сохранить привязку");
    buttons->button(QDialogButtonBox::Ok)->setAutoDefault(false);
    buttons->button(QDialogButtonBox::Cancel)->setDefault(true);
    const auto enable=[=] {
        buttons->button(QDialogButtonBox::Ok)->setEnabled(owner->currentData().toLongLong()>0
            && !url->text().trimmed().isEmpty());
    };
    connect(owner,&QComboBox::currentIndexChanged,&dialog,enable);
    connect(url,&QLineEdit::textChanged,&dialog,enable);
    connect(buttons,&QDialogButtonBox::accepted,&dialog,&QDialog::accept);
    connect(buttons,&QDialogButtonBox::rejected,&dialog,&QDialog::reject);
    layout->addRow(buttons);
    enable();
    if (dialog.exec()!=QDialog::Accepted) return;
    submitRegistry({{"op","catalog_bind"},{"consent","BIND_CATALOG_ORIGINAL"},
        {"selection",row},{"external",catalogExternalPath_},
        {"account",QJsonValue(owner->currentData().toLongLong())},
        {"url",url->text().trimmed()},{"allow_create",create->isChecked()}});
}

void Window::attachCatalogToc() {
    if (!catalogToc_->isEnabled()) return;
    const auto selected=catalogSelection();
    if (selected.size()!=1) return;
    const auto row=selected.at(0).toObject();
    const auto result=catalogRequest({{"op","details"},{"selection",row}});
    if (result["key"]!=row["key"] || !result["book"].isObject()) return;
    const auto book=result["book"].toObject();
    QDialog dialog(this);
    dialog.setWindowTitle("Оглавление China Manager");
    auto *layout=new QFormLayout(&dialog);
    auto *notice=new QLabel("Выберите источник уже явно привязанного оригинала. "
        "Сохраняются только строки оглавления; тексты и переводы не изменяются. "
        "Изменение ранее подтверждённых глав и смешивание источников запрещены.");
    notice->setWordWrap(true);
    layout->addRow(notice);
    auto *source=new QComboBox;
    for (const auto &entry:book["sources"].toArray()) {
        const auto item=entry.toObject();
        const auto url=item["book_url"].toString();
        if (!url.isEmpty() && !item["external_book_id"].toVariant().toString().isEmpty())
            source->addItem(url,url);
    }
    if (!source->count()) {
        QMessageBox::warning(this,"Оглавление","Нет подходящих источников в выбранной книге.");
        delete source;
        return;
    }
    source->setSizeAdjustPolicy(QComboBox::AdjustToMinimumContentsLengthWithIcon);
    source->setMinimumContentsLength(24);
    layout->addRow("Источник:",source);
    auto *buttons=new QDialogButtonBox(QDialogButtonBox::Ok|QDialogButtonBox::Cancel);
    buttons->button(QDialogButtonBox::Ok)->setText("Подключить / обновить");
    buttons->button(QDialogButtonBox::Ok)->setAutoDefault(false);
    buttons->button(QDialogButtonBox::Cancel)->setDefault(true);
    connect(buttons,&QDialogButtonBox::accepted,&dialog,&QDialog::accept);
    connect(buttons,&QDialogButtonBox::rejected,&dialog,&QDialog::reject);
    layout->addRow(buttons);
    if (dialog.exec()!=QDialog::Accepted) return;
    submitRegistry({{"op","catalog_toc"},{"consent","ATTACH_EXTERNAL_CATALOG_TOC"},
        {"selection",row},{"external",catalogExternalPath_},{"source_url",source->currentData().toString()}});
}

void Window::changeCatalogAccount() {
    if (!catalogAccount_->isEnabled()) return;
    const auto selected=catalogSelection();
    if (selected.size()!=1) return;
    const auto row=selected.at(0).toObject();
    const auto project=catalogRequest({{"op","project"},{"selection",row}});
    const auto previous=project["account_id"].toInteger(-1);
    if (previous<0 || project["project_id"]!=row["project_id"]
        || project["rulate_book_id"]!=row["rulate_id"]) {
        QMessageBox::warning(this,"Аккаунт книги","Проект изменился. Обновите каталог.");
        return;
    }
    QDialog dialog(this);
    dialog.setObjectName("book_catalog_account_dialog");
    dialog.setWindowTitle("Аккаунт доступа к книге Rulate");
    auto *layout=new QFormLayout(&dialog);
    auto *notice=new QLabel("Назначается только локальный аккаунт доступа. Книга на Rulate, "
        "тексты, переводы, главы и история остаются прежними. Активные платные кампании "
        "и незавершённые операции блокируют смену. Рекламные вставки потребуют сверки. "
        "Перед записью создаётся проверенная резервная копия базы.");
    notice->setWordWrap(true);
    layout->addRow(notice);
    auto *owner=new QComboBox;
    owner->setObjectName("book_catalog_account_owner");
    owner->addItem("Выберите аккаунт",QVariant{});
    for (int i=0;i<accountModel_->rowCount();++i) {
        const auto id=accountModel_->index(i,0).data(Qt::UserRole).toLongLong();
        if (id<=0) continue;
        owner->addItem(QString("%1 (#%2)").arg(accountModel_->index(i,1).data().toString()).arg(id),id);
        if (id==previous) owner->setCurrentIndex(owner->count()-1);
    }
    layout->addRow("Аккаунт:",owner);
    auto *confirm=new QCheckBox("Я проверил право нового аккаунта изменять эту же книгу на Rulate");
    confirm->setObjectName("book_catalog_account_confirm");
    layout->addRow(confirm);
    auto *buttons=new QDialogButtonBox(QDialogButtonBox::Ok|QDialogButtonBox::Cancel);
    buttons->button(QDialogButtonBox::Ok)->setText("Назначить");
    buttons->button(QDialogButtonBox::Ok)->setAutoDefault(false);
    buttons->button(QDialogButtonBox::Cancel)->setDefault(true);
    const auto enable=[=] {
        const auto next=owner->currentData().toLongLong();
        buttons->button(QDialogButtonBox::Ok)->setEnabled(next>0 && next!=previous && confirm->isChecked());
    };
    connect(owner,&QComboBox::currentIndexChanged,&dialog,enable);
    connect(confirm,&QCheckBox::toggled,&dialog,enable);
    connect(buttons,&QDialogButtonBox::accepted,&dialog,&QDialog::accept);
    connect(buttons,&QDialogButtonBox::rejected,&dialog,&QDialog::reject);
    layout->addRow(buttons);
    enable();
    if (dialog.exec()!=QDialog::Accepted || !buttons->button(QDialogButtonBox::Ok)->isEnabled()) return;
    submitRegistry({{"op","catalog_account"},{"consent","CHANGE_BOOK_ACCESS_ACCOUNT"},
        {"selection",row},{"external",catalogExternalPath_},
        {"expected_account",QJsonValue(previous)},{"account",QJsonValue(owner->currentData().toLongLong())},
        {"access_confirmed",confirm->isChecked()}});
}
