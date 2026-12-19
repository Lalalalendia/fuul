//! Native linked-books tab: estimates, browser review and reviewed add-only execution.
#include "window.h"
#include "adaptive_flow.h"
#include "rulate_driver_choice.h"
#include <QFileInfo>
#include <QApplication>
#include <QComboBox>
#include <QElapsedTimer>
#include <QHeaderView>
#include <QJsonDocument>
#include <QMessageBox>
#include <QProgressDialog>
#include <QSignalBlocker>
#include <QSet>
#include <utility>
#include <QTableWidget>
#include <QVBoxLayout>

namespace {
QString idsText(const QJsonArray &values) {
    QStringList text;
    for (const auto &id:values) text.append(QString::number(id.toInteger()));
    return text.join(", ");
}

QTableWidgetItem *cell(const QString &text) {
    return new QTableWidgetItem(text);
}
}

class LinkedNetworkPage final : public QWidget {
public:
    using Reader=std::function<QJsonObject(const QJsonObject&)>;
    explicit LinkedNetworkPage(Reader reader,QWidget *parent=nullptr)
        : QWidget(parent),read_(std::move(reader)) {
        setObjectName("linked_network_page");
        auto *layout=new QVBoxLayout(this);
        auto *notice=new QLabel("Связанные книги Rulate и Erolate. Сначала сверка в Chrome, затем применение проверенного плана. "
            "Существующие ссылки не удаляются.");
        notice->setWordWrap(true);
        layout->addWidget(notice);
        auto *toolbar=new AdaptiveFlow;
        scopes_=new QComboBox;
        scopes_->setObjectName("linked_network_scope");
        toolbar->addWidget(scopes_);
        refresh_=new QPushButton("Обновить список");
        refresh_->setObjectName("linked_network_refresh");
        toolbar->addWidget(refresh_);
        groups_=new QComboBox;
        groups_->setObjectName("linked_network_groups");
        toolbar->addWidget(groups_);
        restore_=new QPushButton("Выбрать книги сети");
        restore_->setObjectName("linked_network_restore");
        toolbar->addWidget(restore_);
        calculate_=new QPushButton("Рассчитать без отправки");
        calculate_->setObjectName("linked_network_calculate");
        toolbar->addWidget(calculate_);
        scan_=new QPushButton("Сверить в Chrome");
        scan_->setObjectName("linked_network_scan");
        toolbar->addWidget(scan_);
        apply_=new QPushButton("Применить сеть");
        apply_->setObjectName("linked_network_apply");
        toolbar->addWidget(apply_);
        layout->addLayout(toolbar);
        summary_=new QLabel("Выберите аккаунт.");
        summary_->setObjectName("linked_network_summary");
        summary_->setTextFormat(Qt::PlainText);
        summary_->setWordWrap(true);
        layout->addWidget(summary_);
        table_=new QTableWidget(0,5);
        table_->setObjectName("linked_network_books");
        table_->setHorizontalHeaderLabels({"ID книги","Название","Связи (снимок/сверка)","Проверено","Предложено добавить"});
        table_->setSelectionMode(QAbstractItemView::ExtendedSelection);
        table_->setSelectionBehavior(QAbstractItemView::SelectRows);
        table_->setEditTriggers(QAbstractItemView::NoEditTriggers);
        table_->setAlternatingRowColors(true);
        table_->horizontalHeader()->setSectionResizeMode(1,QHeaderView::Stretch);
        table_->horizontalHeader()->setSectionResizeMode(4,QHeaderView::Stretch);
        layout->addWidget(table_,1);
        connect(refresh_,&QPushButton::clicked,this,[this]{refresh();});
        connect(scopes_,&QComboBox::currentIndexChanged,this,[this]{load();});
        connect(groups_,&QComboBox::currentIndexChanged,this,[this]{actions();});
        connect(restore_,&QPushButton::clicked,this,[this]{restore();});
        connect(calculate_,&QPushButton::clicked,this,[this]{calculate();});
        connect(scan_,&QPushButton::clicked,this,[this]{calculate(true);});
        connect(apply_,&QPushButton::clicked,this,[this]{apply();});
        connect(table_,&QTableWidget::itemSelectionChanged,this,[this]{clearPlan(); actions();});
        actions();
    }

    void ready(bool ready) {
        ready_=ready;
        actions();
    }

    void refresh() {
        if (!ready_ || busy_) return;
        busy_=true;
        actions();
        const auto old=scopes_->currentData().toJsonObject();
        const auto result=read_({{"op","scopes"}});
        {
            QSignalBlocker blocked(scopes_);
            scopes_->clear();
            for (const auto &entry:result["scopes"].toArray()) {
                const auto row=entry.toObject();
                scopes_->addItem(row["label"].toString(),QVariant::fromValue(row));
                if (row["scope"]==old["scope"] && row["site"]==old["site"])
                    scopes_->setCurrentIndex(scopes_->count()-1);
            }
        }
        busy_=false;
        if (result["scopes"].isArray()) load();
        else {
            reset();
            summary_->setText("Не удалось прочитать список аккаунтов. Базы не изменены.");
            actions();
        }
    }

private:
    QJsonObject scope() const { return scopes_->currentData().toJsonObject(); }
    void actions() {
        const bool available=ready_ && !busy_;
        const auto selected=table_->selectionModel()->selectedRows(0).size();
        const auto count=selected?selected:table_->rowCount();
        refresh_->setEnabled(available);
        scopes_->setEnabled(available && scopes_->count()>0);
        table_->setEnabled(available);
        groups_->setEnabled(available && groups_->count()>0);
        restore_->setEnabled(available && groups_->currentIndex()>=0);
        calculate_->setEnabled(available && count>=2 && count<=1000);
        scan_->setEnabled(calculate_->isEnabled());
        apply_->setEnabled(available && reviewed_["mode"]=="LIVE_OBSERVATION"
            && reviewed_["additions"].toInteger()>0);
        calculate_->setToolTip(count>1000?"Выберите не более 1000 книг":"Только локальный предварительный расчёт");
    }

    void reset() {
        reviewed_={};
        QSignalBlocker blocked(table_);
        table_->clearContents();
        table_->setRowCount(0);
        groups_->clear();
    }

    void clearPlan() {
        reviewed_={};
        for (int i=0;i<table_->rowCount();++i) {
            if (table_->item(i,4)) table_->item(i,4)->setText(QString{});
            for (int column : {2,3}) {
                auto *item=table_->item(i,column);
                if (item) item->setText(item->data(Qt::UserRole).toString());
            }
        }
        summary_->setText(QString("Книг: %1. Выбрано: %2. Снимки локальные, без проверки сайта.")
            .arg(table_->rowCount()).arg(table_->selectionModel()->selectedRows(0).size()));
    }

    void load() {
        if (busy_ || !ready_) return;
        reset();
        const auto current=scope();
        if (current["scope"].toInteger()<=0) {
            summary_->setText("Нет зарегистрированных аккаунтов.");
            actions();
            return;
        }
        busy_=true;
        actions();
        const auto result=read_({{"op","catalog"},{"site",current["site"]},{"scope",current["scope"]}});
        busy_=false;
        if (result["scope"]!=current["scope"] || result["site"]!=current["site"] || !result["books"].isArray()) {
            summary_->setText("Не удалось прочитать каталог или сохранённую сеть.");
            actions();
            return;
        }
        const auto books=result["books"].toArray();
        {
            QSignalBlocker blocked(table_);
            table_->setRowCount(books.size());
            for (int i=0;i<books.size();++i) {
                const auto row=books.at(i).toObject();
                auto *id=cell(QString::number(row["book_id"].toInteger()));
                id->setData(Qt::UserRole,row["book_id"].toInteger());
                table_->setItem(i,0,id);
                table_->setItem(i,1,cell(row["title"].toString()));
                table_->setItem(i,2,cell(row["observed"].isArray()
                    ?QString::number(row["observed"].toArray().size())+": "+idsText(row["observed"].toArray())
                    :"Не проверено"));
                table_->setItem(i,3,cell(row["checked_at"].toString()));
                for (int column : {2,3}) {
                    auto *item=table_->item(i,column);
                    item->setData(Qt::UserRole,item->text());
                }
                table_->setItem(i,4,cell({}));
            }
        }
        for (const auto &entry:result["groups"].toArray()) {
            const auto group=entry.toObject();
            auto name=group["name"].toString();
            if (name.isEmpty()) name=QString("Группа из %1 книг").arg(group["member_ids"].toArray().size());
            groups_->addItem(name+" ["+group["status"].toString()+"]",QVariant::fromValue(group));
        }
        clearPlan();
        actions();
    }

    void restore() {
        const auto group=groups_->currentData().toJsonObject();
        QSet<qint64> ids;
        for (const auto &id:group["member_ids"].toArray()) ids.insert(id.toInteger());
        QSignalBlocker blocked(table_);
        table_->clearSelection();
        int found=0;
        for (int i=0;i<table_->rowCount();++i) {
            if (ids.contains(table_->item(i,0)->data(Qt::UserRole).toLongLong())) {
                table_->selectionModel()->select(table_->model()->index(i,0),
                    QItemSelectionModel::Select|QItemSelectionModel::Rows);
                ++found;
            }
        }
        clearPlan();
        summary_->setText(summary_->text()+QString(" Восстановлено из группы: %1/%2.").arg(found).arg(ids.size()));
        actions();
    }

    void calculate(bool live=false) {
        if (!(live?scan_:calculate_)->isEnabled()) return;
        clearPlan();
        const auto current=scope();
        QJsonArray ids;
        for (const auto &row:table_->selectionModel()->selectedRows(0))
            ids.append(QJsonValue(row.data(Qt::UserRole).toLongLong()));
        if (live && ids.isEmpty()) {
            for (int i=0;i<table_->rowCount();++i)
                ids.append(QJsonValue(table_->item(i,0)->data(Qt::UserRole).toLongLong()));
        }
        const auto count=ids.isEmpty()?table_->rowCount():ids.size();
        busy_=true;
        actions();
        const auto result=read_({{"op",live?"scan":"preview"},{"site",current["site"]},{"scope",current["scope"]},
            {"selected",ids.isEmpty()?QJsonValue(QJsonValue::Null):QJsonValue(ids)}});
        busy_=false;
        if (result["mode"]!=(live?"LIVE_OBSERVATION":"OFFLINE_ESTIMATE") || result["scope"]!=current["scope"]
            || result["site"]!=current["site"] || (live?(result["remote_writes"].toInteger(-1)!=0
                || result["verified"].toInteger(-1)!=count || result["browser_closed"]!=true
                || result["account_owner"].toInteger()<=0 || result["account_user"].toInteger()<=0
                ):result["remote_requests"].toInteger(-1)!=0)
            || result["removals"].toInteger(-1)!=0 || result["books"].toArray().size()!=count) {
            summary_->setText(live?"Сверка не завершена: проверьте аккаунт и доступ к форме в Chrome. Сайт не изменён."
                :"Расчёт не подтверждён. Обновите список и повторите.");
            actions();
            return;
        }
        if (live) reviewed_=result;
        QHash<qint64,QString> proposals;
        QHash<qint64,QJsonObject> fresh;
        for (const auto &entry:result["books"].toArray()) {
            const auto row=entry.toObject();
            auto text=idsText(row["proposed"].toArray());
            if (row["occupied"].isNull()) text="? "+text;
            proposals.insert(row["book_id"].toInteger(),text);
            if (live) fresh.insert(row["book_id"].toInteger(),row);
        }
        for (int i=0;i<table_->rowCount();++i) {
            const auto id=table_->item(i,0)->data(Qt::UserRole).toLongLong();
            table_->item(i,4)->setText(proposals.value(id));
            if (live && fresh.contains(id)) {
                const auto row=fresh.value(id);
                table_->item(i,2)->setText(QString::number(row["occupied"].toInteger())+": "+idsText(row["observed"].toArray()));
                table_->item(i,3)->setText(row["checked_at"].toString());
            }
        }
        const auto metrics=result["metrics"].toObject();
        const auto diameter=metrics["diameter"].isNull()?QString("не связана"):
            QString::number(metrics["diameter"].toInteger());
        summary_->setText((live?QString("СВЕРЕНО В CHROME (в памяти, без сохранения). "):QString())+
            QString("ПРЕДВАРИТЕЛЬНО: книг %1; новых связей до %2; удалений 0; "
            "без снимка %3. Диаметр: %4; среднее %5; недостижимых пар %6. "
            "Ни одной записи на сайт не отправлено.")
            .arg(count).arg(result["additions"].toInteger()).arg(result["unknown"].toInteger())
            .arg(diameter).arg(metrics["mean_distance"].toDouble(),0,'f',3)
            .arg(metrics["unreachable"].toInteger()));
        actions();
    }

    void apply() {
        if (!apply_->isEnabled()) return;
        const auto plan=reviewed_;
        const auto current=scope();
        if (plan["site"]!=current["site"] || plan["scope"]!=current["scope"]) return;
        QJsonArray rows,ids;
        for (const auto &value:plan["books"].toArray()) {
            const auto row=value.toObject();
            ids.append(row["book_id"]);
            rows.append(QJsonObject{{"book_id",row["book_id"]},{"observed",row["observed"]},
                {"proposed",row["proposed"]}});
        }
        if (QMessageBox::question(this,"Применить сеть",
            QString("Добавить до %1 связей для %2 книг в аккаунте «%3»? "
                "Перед записью связи будут перечитаны. Удалений не будет.")
                .arg(plan["additions"].toInteger()).arg(ids.size()).arg(scopes_->currentText()),
            QMessageBox::Yes|QMessageBox::No,QMessageBox::No)!=QMessageBox::Yes) return;
        clearPlan();
        busy_=true;
        actions();
        const auto result=read_({{"op","apply"},{"site",current["site"]},{"scope",current["scope"]},
            {"selected",ids},{"reviewed",rows},{"expected_owner",plan["account_owner"]},
            {"expected_user",plan["account_user"]},{"consent","APPLY_REVIEWED_NETWORK"}});
        busy_=false;
        if (result["mode"]!="NETWORK_APPLICATION" || result["site"]!=current["site"]
            || result["scope"]!=current["scope"] || result["removals"].toInteger(-1)!=0) {
            summary_->setText("Операция завершилась без подтверждённого отчёта. Часть ссылок могла быть добавлена. "
                "Перед повтором обязательно выполните новую сверку Chrome.");
        } else {
            const auto done=result["confirmed"].toInteger();
            const auto planned=result["planned"].toInteger();
            const auto status=result["status"]=="VERIFIED" && done==planned && result["browser_closed"]==true
                ?QString("Применение подтверждено."):QString("Остановлено; требуется проверка.");
            summary_->setText(QString("%1 Подтверждено добавлений: %2/%3. Книг проверено: %4. %5 "
                "Перед новым применением выполните свежую сверку.")
                .arg(status).arg(done).arg(planned).arg(result["checked"].toInteger())
                .arg(result["error"].toString().left(300)));
        }
        actions();
    }

    Reader read_;
    QJsonObject reviewed_;
    QComboBox *scopes_=nullptr,*groups_=nullptr;
    QPushButton *refresh_=nullptr,*restore_=nullptr,*calculate_=nullptr,*scan_=nullptr,*apply_=nullptr;
    QLabel *summary_=nullptr;
    QTableWidget *table_=nullptr;
    bool ready_=false,busy_=false;
};

QWidget *Window::buildLinkedNetwork() {
    linkedNetwork_=new LinkedNetworkPage([this](const QJsonObject &request){
        return linkedNetworkRequest(request);
    });
    connect(tabs_,&QTabWidget::currentChanged,this,[this](int index){
        if (index==3 && workspaceRegistry_ && loaded() && collectionIdle()) linkedNetwork_->refresh();
    });
    return linkedNetwork_;
}

void Window::updateLinkedNetworkActions() {
    if (linkedNetwork_) linkedNetwork_->ready(workspaceRegistry_ && loaded() && collectionIdle());
}

QJsonObject Window::linkedNetworkRequest(const QJsonObject &request) {
    if (!workspaceRegistry_ || !loaded() || !collectionIdle()) return {};
    const auto input=QJsonDocument(request).toJson(QJsonDocument::Compact)+'\n';
    const bool applying=request["op"]=="apply";
    const bool live=applying || request["op"]=="scan";
    if (input.size()>(live?1048576:262144)) return {};
    collectionActive_=true;
    updateCounters();
    const auto db=backend_.arguments().front();
    QStringList args{"--linked-network",db};
    if (live) {
        const auto root=QFileInfo(db).absolutePath();
        const auto driver=chooseRulateDriver(root,this);
        if (driver.isEmpty()) {
            collectionActive_=false;
            updateCounters();
            return {};
        }
        args={"--linked-network-scan",root,driver};
    }
    QProgressDialog wait(applying?"Применение сети в Chrome…":(live?"Чтение связанных книг в Chrome…":"Локальная сверка сети…"),
        live?QString("Остановить"):QString(),0,0,this);
    if (!live) wait.setCancelButton(nullptr);
    wait.setWindowModality(Qt::ApplicationModal);
    wait.setMinimumDuration(0);
    wait.show();
    QProcess process;
    process.start(backend_.program(),args);
    bool ok=process.waitForStarted(5000) && process.write(input)==input.size();
    if (!live) process.closeWriteChannel();
    bool stopped=false;
    QElapsedTimer cancellationClock;
    QByteArray output,progress;
    QElapsedTimer clock;
    clock.start();
    while (process.state()!=QProcess::NotRunning) {
        process.waitForFinished(100);
        output+=process.readAllStandardOutput();
        const auto diagnostics=process.readAllStandardError();
        if (live && !stopped) {
            progress+=diagnostics;
            while (progress.contains('\n')) {
                const auto end=progress.indexOf('\n');
                const auto line=progress.left(end).trimmed();
                progress.remove(0,end+1);
                const QByteArray prefix(applying?"NETWORK_APPLY_PROGRESS ":"NETWORK_SCAN_PROGRESS ");
                if (line.startsWith(prefix))
                    wait.setLabelText((applying?QString("Подтверждено добавлений: "):QString("Чтение связанных книг в Chrome: "))
                        +QString::fromLatin1(line.mid(prefix.size())));
            }
            if (progress.size()>16384) progress.clear();
        }
        if (live && wait.wasCanceled() && !stopped) {
            stopped=true;
            cancellationClock.start();
            process.write("x",1);
            process.closeWriteChannel();
        }
        const auto budget=live?60000LL+(applying?600000LL:60000LL)*request["selected"].toArray().size():60000LL;
        if (!ok || output.size()>32*1024*1024 || clock.elapsed()>budget
            || (stopped && cancellationClock.elapsed()>60000)) {
            ok=false;
            process.kill();
            process.waitForFinished(-1);
        }
        if (live) QApplication::processEvents();
        else QApplication::processEvents(QEventLoop::ExcludeUserInputEvents);
    }
    output+=process.readAllStandardOutput();
    const auto result=ok && (!stopped || applying) && process.exitCode()==0 && process.exitStatus()==QProcess::NormalExit
        && output.size()<=32*1024*1024?QJsonDocument::fromJson(output).object():QJsonObject{};
    collectionActive_=false;
    wait.close();
    updateCounters();
    return result;
}
