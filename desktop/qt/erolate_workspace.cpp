//! Local Erolate manager. All operations delegate to the scoped Rust ledger.
#include "erolate_workspace.h"
#include "window.h"
#include <QApplication>
#include <QCloseEvent>
#include <QComboBox>
#include <QFileInfo>
#include <QDir>
#include <QEventLoop>
#include <QHeaderView>
#include <QHBoxLayout>
#include <QJsonDocument>
#include <QLabel>
#include <QMessageBox>
#include <QProcess>
#include <QProgressDialog>
#include <QPushButton>
#include <QSignalBlocker>
#include <QSplitter>
#include <QTableWidget>
#include <QVBoxLayout>

namespace {
QTableWidget *table(const QString &name,const QStringList &headings) {
    auto *result=new QTableWidget(0,headings.size());
    result->setObjectName(name);
    result->setHorizontalHeaderLabels(headings);
    result->setSelectionBehavior(QAbstractItemView::SelectRows);
    result->setSelectionMode(QAbstractItemView::SingleSelection);
    result->setEditTriggers(QAbstractItemView::NoEditTriggers);
    result->horizontalHeader()->setSectionResizeMode(1,QHeaderView::Stretch);
    return result;
}
void row(QTableWidget *table,int index,const QStringList &values) {
    for (int col=0;col<values.size();++col)
        table->setItem(index,col,new QTableWidgetItem(values[col]));
}
}

ErolateWorkspace::ErolateWorkspace(const QString &program,const QString &root,qint64 owner,QWidget *parent)
    :QDialog(parent),program_(program),root_(root),owner_(owner) {
    setObjectName("erolate_workspace");
    setWindowTitle("Erolate — локальное управление");
    resize(960,620);
    auto *layout=new QVBoxLayout(this);
    auto *hint=new QLabel("Выбранный аккаунт Rulate. Сохранённые пары и история рекламы сохраняются. "
        "Каталог можно сверить с сайтом; размещение рекламы требует отдельного подтверждения плана.");
    hint->setWordWrap(true);
    layout->addWidget(hint);
    auto *top=new QHBoxLayout;
    links_=new QComboBox;
    links_->setObjectName("erolate_links");
    initialize_=new QPushButton("Подготовить базу");
    add_=new QPushButton("Добавить привязку");
    refresh_=new QPushButton("Перечитать");
    top->addWidget(new QLabel("Erolate:"));
    top->addWidget(links_,1);
    for (auto *button:{initialize_,add_,refresh_}) top->addWidget(button);
    layout->addLayout(top);
    auto *split=new QSplitter(Qt::Horizontal);
    auto *left=new QWidget;
    auto *l=new QVBoxLayout(left);
    l->addWidget(new QLabel("Каталог Erolate"));
    books_=table("erolate_books",{"ID","Название","Состояние"});
    l->addWidget(books_,1);
    auto *right=new QWidget;
    auto *r=new QVBoxLayout(right);
    r->addWidget(new QLabel("Книги Rulate"));
    projects_=table("erolate_projects",{"ID","Название","Пара Erolate"});
    r->addWidget(projects_,1);
    split->addWidget(left);
    split->addWidget(right);
    layout->addWidget(split,1);
    auto *actions=new QHBoxLayout;
    sync_=new QPushButton("Синхронизация с сайтом");
    sync_->setObjectName("erolate_sync");
    import_=new QPushButton("Импорт каталога JSON");
    exclude_=new QPushButton("Исключить / вернуть");
    exclude_->setObjectName("erolate_exclusion");
    match_=new QPushButton("Связать выбранные");
    unmatch_=new QPushButton("Удалить связь");
    auto_=new QPushButton("Автосопоставление");
    ads_=new QPushButton("План рекламы");
    ads_->setObjectName("erolate_ad_preview");
    auto_->setObjectName("erolate_auto_match");
    for (auto *button:{sync_,import_,exclude_,match_,unmatch_,auto_}) actions->addWidget(button);
    layout->addLayout(actions);
    layout->addWidget(ads_);
    receipts_=new QLabel;
    receipts_->setTextFormat(Qt::PlainText);
    receipts_->setObjectName("erolate_receipts");
    layout->addWidget(receipts_);
    status_=new QLabel("Чтение локальной базы…");
    status_->setTextFormat(Qt::PlainText);
    status_->setWordWrap(true);
    status_->setObjectName("erolate_status");
    layout->addWidget(status_);
    auto *close=new QPushButton("Закрыть");
    layout->addWidget(close);
    connect(close,&QPushButton::clicked,this,&ErolateWorkspace::reject);
    connect(links_,qOverload<int>(&QComboBox::currentIndexChanged),this,[this]{if(!busy_) reload(link());});
    connect(books_,&QTableWidget::itemSelectionChanged,this,[this]{controls();});
    connect(projects_,&QTableWidget::itemSelectionChanged,this,[this]{controls();});
    connect(initialize_,&QPushButton::clicked,this,[this]{initialize();});
    connect(add_,&QPushButton::clicked,this,[this]{addLink();});
    connect(refresh_,&QPushButton::clicked,this,[this]{reload(link());});
    connect(sync_,&QPushButton::clicked,this,[this]{syncCatalog();});
    connect(import_,&QPushButton::clicked,this,[this]{importCatalog();});
    connect(exclude_,&QPushButton::clicked,this,[this]{exclude();});
    connect(match_,&QPushButton::clicked,this,[this]{matchBook(false);});
    connect(unmatch_,&QPushButton::clicked,this,[this]{matchBook(true);});
    connect(auto_,&QPushButton::clicked,this,[this]{autoMatch();});
    connect(ads_,&QPushButton::clicked,this,[this]{previewAds();});
    controls();
}

void ErolateWorkspace::reject() {
    if (busy_) {
        closing_=true;
        if (syncJob_) syncJob_->reject();
        return;
    }
    QDialog::reject();
}
void ErolateWorkspace::closeEvent(QCloseEvent *event) {
    if (busy_) { reject(); event->ignore(); }
    else QDialog::closeEvent(event);
}

QJsonObject ErolateWorkspace::call(const QJsonObject &request,bool write) {
    if (busy_ || closing_ || (write && uncertain_)) return {};
    const auto data=QJsonDocument(request).toJson(QJsonDocument::Compact)+'\n';
    if (data.size()>65536) {
        status_->setText("Запрос превышает лимит 64 КиБ. Каталог не изменён.");
        return {};
    }
    busy_=true;
    controls();
    QProgressDialog wait("Локальная операция Erolate…",QString(),0,0,this);
    wait.setCancelButton(nullptr);
    wait.setWindowModality(Qt::WindowModal);
    wait.setMinimumDuration(0);
    wait.show();
    QProcess process;
    process.start(program_,{"--workspace-erolate",root_,QString::number(owner_)});
    const bool started=process.waitForStarted(5000);
    bool sent=false;
    if (started) {
        sent=process.write(data)==data.size();
        process.closeWriteChannel();
        while (process.state()!=QProcess::NotRunning) {
            process.waitForFinished(100);
            QApplication::processEvents(QEventLoop::ExcludeUserInputEvents);
        }
    }
    const auto bytes=process.readAllStandardOutput();
    process.readAllStandardError();
    const bool clean=started && sent && process.exitStatus()==QProcess::NormalExit && process.exitCode()==0;
    QJsonParseError error;
    const auto doc=QJsonDocument::fromJson(bytes,&error);
    const auto result=doc.object();
    const bool confirmed=clean && bytes.size()<=16*1024*1024 && error.error==QJsonParseError::NoError
        && !result.isEmpty() && result["remote_requests"]==0;
    if (!confirmed) {
        if (write && started && (clean || process.exitStatus()!=QProcess::NormalExit)) uncertain_=true;
        status_->setText(uncertain_?"Результат не подтверждён. Повторите чтение после перезапуска, не повторяйте запись."
            :"Операция не подтверждена. Проверьте локальные данные и выбранные записи.");
    }
    busy_=false;
    controls();
    if (closing_) QDialog::reject();
    return confirmed?result:QJsonObject{};
}

qint64 ErolateWorkspace::link() const { return links_->currentData().toLongLong(); }
QJsonObject ErolateWorkspace::selectedBook() const {
    const auto rows=snapshot_["selected"].toObject()["books"].toArray();
    const int index=books_->currentRow();
    return index>=0 && index<rows.size()?rows[index].toObject():QJsonObject{};
}
QJsonObject ErolateWorkspace::selectedProject() const {
    const auto rows=snapshot_["projects"].toArray();
    const int index=projects_->currentRow();
    return index>=0 && index<rows.size()?rows[index].toObject():QJsonObject{};
}
QJsonObject ErolateWorkspace::selectedMatch(qint64 project) const {
    for (const auto &value:snapshot_["selected"].toObject()["matches"].toArray())
        if (value.toObject()["project_id"].toInteger()==project) return value.toObject();
    return {};
}

void ErolateWorkspace::controls() {
    const bool ready=!busy_ && !closing_ && !uncertain_ && snapshot_["state"]=="ready";
    const bool selected=ready && link()>0 && snapshot_["selected"].toObject()["link"].toObject()["id"].toInteger()==link();
    const auto book=selectedBook(),project=selectedProject();
    initialize_->setEnabled(!busy_ && !closing_ && !uncertain_ && snapshot_["state"]=="initialize_required");
    add_->setEnabled(ready);
    refresh_->setEnabled(!busy_ && !closing_ && !uncertain_);
    links_->setEnabled(ready);
    sync_->setEnabled(selected);
    import_->setEnabled(selected);
    exclude_->setEnabled(selected && book["book_id"].toInteger()>0);
    match_->setEnabled(selected && book["book_id"].toInteger()>0 && book["active"]==1
        && book["excluded"]==0 && project["id"].toInteger()>0
        && selectedMatch(project["id"].toInteger())["book_id"]!=book["book_id"]);
    unmatch_->setEnabled(selected && project["id"].toInteger()>0
        && selectedMatch(project["id"].toInteger())["book_id"].toInteger()>0);
    auto_->setEnabled(selected);
    ads_->setEnabled(selected && !snapshot_["selected"].toObject()["matches"].toArray().isEmpty());
}

void ErolateWorkspace::reload(qint64 preferred) {
    auto value=call({{"action","status"},{"link",preferred>0?QJsonValue(preferred):QJsonValue(QJsonValue::Null)}});
    if (closing_ || value["account"].toInteger()!=owner_ || !value["links"].isArray() || !value["projects"].isArray()) {
        snapshot_=QJsonObject{};
        render(snapshot_,0);
        return;
    }
    if (preferred<=0 && !value["links"].toArray().isEmpty()) {
        preferred=value["links"].toArray().first().toObject()["id"].toInteger();
        value=call({{"action","status"},{"link",preferred}});
        if (closing_ || value["account"].toInteger()!=owner_ || !value["links"].isArray()
            || !value["projects"].isArray()) {
            snapshot_=QJsonObject{};
            render(snapshot_,0);
            return;
        }
    }
    if (preferred>0 && value["state"]=="ready" && value["selected"].toObject()["link"].toObject()["id"].toInteger()!=preferred) {
        snapshot_=QJsonObject{};
        render(snapshot_,0);
        status_->setText("Выбранная привязка не подтверждена.");
        return;
    }
    snapshot_=value;
    render(snapshot_,preferred);
    status_->setText(snapshot_["state"]=="ready"?"Локальное состояние прочитано. Запросов к сайту нет."
        :"Требуется подготовить существующую базу Erolate. История будет сохранена.");
}

void ErolateWorkspace::render(const QJsonObject &snapshot,qint64 preferred) {
    const QSignalBlocker blockLinks(links_),blockBooks(books_),blockProjects(projects_);
    links_->clear();
    for (const auto &value:snapshot["links"].toArray()) {
        const auto item=value.toObject();
        links_->addItem(QString("%1 (ID %2)").arg(item["erolate_login"].toString())
            .arg(item["erolate_user_id"].toInteger()),item["id"].toInteger());
    }
    links_->setCurrentIndex(links_->findData(preferred));
    const auto selected=snapshot["selected"].toObject();
    const auto books=selected["books"].toArray();
    books_->setRowCount(books.size());
    for (int i=0;i<books.size();++i) {
        const auto book=books[i].toObject();
        row(books_,i,{QString::number(book["book_id"].toInteger()),book["title"].toString(),
            book["excluded"]==1?"Исключена":book["active"]==1?"Активна":"Не в каталоге"});
    }
    const auto projects=snapshot["projects"].toArray();
    projects_->setRowCount(projects.size());
    for (int i=0;i<projects.size();++i) {
        const auto project=projects[i].toObject();
        const auto pair=selectedMatch(project["id"].toInteger());
        row(projects_,i,{QString::number(project["id"].toInteger()),project["title_ru"].toString(),
            pair.isEmpty()?"—":QString("%1 (%2)").arg(pair["book_id"].toInteger()).arg(pair["origin"].toString())});
    }
    QStringList counts;
    for (const auto &value:selected["receipt_counts"].toArray()) {
        const auto receipt=value.toObject();
        counts<<QString("%1: %2").arg(receipt["status"].toString()).arg(receipt["count"].toInteger());
    }
    const auto last=selected["link"].toObject()["last_sync_at"].toString();
    receipts_->setText("Журнал рекламы: "+(counts.isEmpty()?QString("нет записей"):counts.join(" · "))
        +" | Последняя полная сверка: "+(last.isEmpty()?QString("—"):last+" UTC"));
    controls();
}

void Window::openWorkspaceErolate() {
    if (!workspaceRegistry_ || !loaded() || !fixtureWritable()) return;
    const auto owners=accounts_->selectionModel()->selectedRows(0);
    if (owners.size()!=1) return;
    const auto owner=owners.front().data(Qt::UserRole).toLongLong();
    if (owner<=0) return;
    const auto root=QFileInfo(backend_.arguments().front()).dir().absolutePath();
    collectionActive_=true;
    ErolateWorkspace dialog(backend_.program(),root,owner,this);
    collectionJob_=&dialog;
    updateRegistryActions();
    QTimer::singleShot(0,&dialog,[&dialog]{dialog.reload();});
    dialog.exec();
    collectionJob_.clear();
    collectionActive_=false;
    collectionUncertain_=dialog.uncertain();
    updateRegistryActions();
}
