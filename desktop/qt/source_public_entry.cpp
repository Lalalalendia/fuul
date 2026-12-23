//! Ordinary workspace public-source preview and explicit missing-chapter selection.
#include "window.h"
#include "automation_source.h"
#include "collection_dialog.h"
#include "rulate_driver_choice.h"
#include <QApplication>
#include <QDialogButtonBox>
#include <QDir>
#include <QFileInfo>
#include <QElapsedTimer>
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
    const QRegularExpression book("^https://(?:www\\.)?(?:(69shuba\\.com|101kanshu\\.com|101kks\\.com|twkan\\.com)/book/[0-9]{1,20}(?:\\.html?|/index\\.html|/)?|(twbook\\.cc|timotxt\\.com)/[0-9]{1,20}(?:/dir)?/?|(greatlyname\\.com)/shu/[0-9]{1,20}\\.html/?|(qidiy\\.com)/book/[0-9]{1,20}/?|(ixdzs\\.tw|ixdzs8\\.com)/read/[0-9]{1,20}/?|(quanben-xiaoshuo\\.com)/n/[A-Za-z0-9_-]{1,128}(?:/xiaoshuo\\.html)?/?|(nana00\\.com)/xs[0-9]{1,20}/?|(ttks\\.tw)/novel/chapters/[A-Za-z0-9_-]{1,128}(?:/index\\.html)?/?|(ffxs8\\.com)/trxs/[0-9]{1,20}\\.html/?|(fictionzone\\.net)/novel/[a-z0-9-]{1,128}/?|((?:m\\.)?xqishuta\\.net)/Shtml[0-9]{1,20}\\.html/?|(biquge\\.tw)/book/[A-Za-z0-9_-]{1,128}\\.html/?|(m\\.po18cg\\.com|m\\.u9mm\\.com)/novel/[A-Za-z0-9_-]{1,128}\\.html/?|(pinellianovel\\.com)/books/[A-Za-z0-9_-]{1,128}\\.html/?|(seyuwen\\.com|xxbiqu\\.com)/book/[A-Za-z0-9_-]{1,128}/?|(westnovel\\.com)/dd/[A-Za-z0-9_-]{1,128}/?|(wtr-lab\\.com)/(?:en/)?novel/[0-9]{1,20}/?|(quanben5\\.com)/n/[A-Za-z0-9_-]{1,128}/?|(shubaowb\\.com)/novel/[0-9]{1,20}/dir/1\\.html/?|(sudugu\\.org)/[0-9]{1,20}/?|(banxianovel\\.com)/book/[0-9]{1,20}\\.html/?|(banxiatw\\.com)/banxia/[0-9]{1,20}\\.html/?)$");
    const auto match=book.match(url);
    const auto host=domain.startsWith("www.")?domain.mid(4):domain;
    QString matchedHost;
    for (int i=1;i<=22;++i) {
        if (!match.captured(i).isEmpty()) { matchedHost=match.captured(i); break; }
    }
    return match.hasMatch() && host==matchedHost && source["id"].toInteger()>0
        && source["catalog_kind"].isNull();
}

bool dynamicSource(const QJsonObject &source) {
    auto domain=source["domain"].toString();
    if (domain.startsWith("www.")) domain=domain.mid(4);
    return domain=="ixdzs.tw" || domain=="ixdzs8.com" || domain=="fictionzone.net"
        || domain=="banxianovel.com" || domain=="banxiatw.com";
}

bool addBrowserDriver(const QJsonObject &source,const QString &root,QWidget *parent,QJsonObject &request) {
    if (!dynamicSource(source)) return true;
    const auto driver=chooseRulateDriver(root,parent);
    if (driver.isEmpty()) return false;
    request["browser_driver"]=driver;
    return true;
}

QJsonObject readReview(QWidget *parent,const QString &program,const QStringList &scope,
                       const QString &mode,const QJsonObject &request) {
    auto args=scope;
    args.prepend(mode);
    const bool readOnly=request["consent"]=="READ_PUBLIC_SOURCE_CATALOG" && !request.contains("browser_driver");
    QProgressDialog wait(request.contains("browser_driver")
        ?QString("Чтение в Chrome. При необходимости войдите вручную и вернитесь к выбранной странице…")
        :QString("Читается открытое оглавление выбранной книги…"),readOnly?QString("Остановить"):QString(),0,0,parent);
    if (!readOnly) wait.setCancelButton(nullptr);
    wait.setWindowModality(Qt::ApplicationModal);
    wait.setMinimumDuration(0);
    wait.show();
    QProcess process;
    process.start(program,args);
    if (!process.waitForStarted(5000)) return {};
    const auto bytes=QJsonDocument(request).toJson(QJsonDocument::Compact)+'\n';
    if (process.write(bytes)!=bytes.size()) { process.closeWriteChannel(); process.waitForFinished(30000); return {}; }
    process.closeWriteChannel();
    while (process.state()!=QProcess::NotRunning) {
        process.waitForFinished(100);
        if (readOnly) {
            QApplication::processEvents();
            const auto progress=process.readAllStandardError().split('\n');
            for (const auto &line:progress) {
                if (line.startsWith("FFXS8_CATALOG_PROGRESS "))
                    wait.setLabelText("FFXS8: проверено физических страниц "+QString::fromLatin1(line.mid(23)).trimmed());
            }
            if (wait.wasCanceled()) {
                process.kill();
                process.waitForFinished(3000);
                return {};
            }
        } else {
            QApplication::processEvents(QEventLoop::ExcludeUserInputEvents);
        }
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
    auto *hint=new QLabel(QString("Глав в оглавлении: %1. Доступно для сбора: %2. "
        "Выберите до 32 глав. Сохранённые тексты не заменяются; пустые строки нового TOC можно заполнить. "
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

bool Window::syncPublicSourceToc(const QJsonObject &source,qint64 account,qint64 project,QWidget *parent) {
    if (!publicCollectionAvailable(source) || account<=0 || project<=0
        || source["project_id"].toInteger()!=project) return false;
    const auto owners=accounts_->selectionModel()->selectedRows(0);
    if (owners.size()!=1 || owners.front().data(Qt::UserRole).toLongLong()!=account) return false;
    const QDir root=QFileInfo(backend_.arguments().front()).dir();
    const QStringList scope{root.absolutePath(),QString::number(account),QString::number(project),
        QString::number(source["id"].toInteger())};
    QJsonObject request{{"consent","READ_PUBLIC_SOURCE_CATALOG"}};
    if (!addBrowserDriver(source,root.absolutePath(),parent,request)) return false;
    const auto review=readReview(parent,backend_.program(),scope,"--workspace-source-review",request);
    const auto hash=review["fingerprint"].toString();
    const auto rows=review["toc"].toArray();
    if (hash.size()!=64 || rows.isEmpty() || rows.size()>5000
        || review["source"].toObject()["id"]!=source["id"]
        || review["source"].toObject()["source_url"]!=source["source_url"]) {
        QMessageBox::warning(parent,"Оглавление","Не удалось подтвердить оглавление. Проверьте адрес и сайт.");
        return false;
    }
    if (QMessageBox::question(parent,"Оглавление",
        QString("Найдено %1 глав. Записать оглавление без загрузки текстов? "
                "Существующие записи и тексты не изменяются.").arg(rows.size()),
        QMessageBox::Yes|QMessageBox::No,QMessageBox::No)!=QMessageBox::Yes) return false;
    request["consent"]="SAVE_PUBLIC_SOURCE_CATALOG";
    request["expected"]=hash;
    const auto saved=readReview(parent,backend_.program(),scope,"--workspace-source-review",request);
    const auto result=saved["result"].toObject();
    if (saved["status"]!="TOC_SAVED" || saved["source"]!=source["id"]
        || result["toc_count"].toInteger()!=rows.size() || result["added"].toInteger(-1)<0) {
        QMessageBox::warning(parent,"Оглавление","Запись не подтверждена. Возможно, оглавление изменилось.");
        return false;
    }
    QMessageBox::information(parent,"Оглавление",QString("Глав: %1. Добавлено строк: %2. Тексты не скачивались.")
        .arg(rows.size()).arg(result["added"].toInteger()));
    return true;
}

bool Window::startPublicCollection(const QJsonObject &source,qint64 account,qint64 project,
                                  std::function<void(bool,bool)> done) {
    if (!publicCollectionAvailable(source) || !done || account<=0 || project<=0
        || source["project_id"].toInteger()!=project) return false;
    const auto owners=accounts_->selectionModel()->selectedRows(0);
    if (owners.size()!=1 || owners.front().data(Qt::UserRole).toLongLong()!=account) return false;
    if (QMessageBox::question(this,"Читать открытый источник",
        (source["domain"].toString().endsWith("fictionzone.net")
            || source["domain"].toString().endsWith("banxianovel.com")
            || source["domain"].toString().endsWith("banxiatw.com"))
            ?QString("Открыть источник в отдельном видимом Chrome? Вход и проверка выполняются только вручную. "
                     "Будут сохранены только полностью доступные главы. При новом задании может понадобиться повторный вход.")
            :dynamicSource(source)
            ?QString("Раскрыть полное оглавление в отдельном Chrome без входа в аккаунт? "
                     "Тексты читаются обычным HTTPS; при отказе сбор остановится.")
            :QString("Запросить оглавление указанного сайта? Используется обычный HTTPS-запрос без аккаунта, cookies "
                     "и обхода ограничений. Собирайте только материалы, которые вам разрешено использовать."),
        QMessageBox::Yes|QMessageBox::No,QMessageBox::No)!=QMessageBox::Yes) return false;
    const QDir root=QFileInfo(backend_.arguments().front()).dir();
    const QStringList scope{root.absolutePath(),QString::number(account),QString::number(project),
        QString::number(source["id"].toInteger())};
    QJsonObject payload{{"consent","READ_PUBLIC_SOURCE_CATALOG"}};
    if (!addBrowserDriver(source,root.absolutePath(),this,payload)) return false;
    const auto review=readReview(this,backend_.program(),scope,"--workspace-source-review",payload);
    const auto fingerprint=review["fingerprint"].toString();
    if (fingerprint.size()!=64 || review["source"].toObject()["id"]!=source["id"]
        || review["source"].toObject()["source_url"]!=source["source_url"]) {
        QMessageBox::warning(this,"Сбор","Оглавление не подтверждено. Проверьте адрес, доступность сайта и совпадение сохранённых глав.");
        return false;
    }
    if (review["missing"].toArray().isEmpty()) {
        QMessageBox::information(this,"Сбор","Нет доступных отсутствующих текстов. Сохранённые главы не заменяются.");
        return false;
    }
    const auto indexes=choosePublicChapters(this,review);
    if (indexes.isEmpty()) return false;
    auto args=scope;
    args.prepend("--workspace-source-collect");
    payload["consent"]="COLLECT_APPROVED_PUBLIC_SOURCE";
    payload["expected"]=fingerprint;
    payload["indexes"]=indexes;
    const auto request=QJsonDocument(payload).toJson(QJsonDocument::Compact);
    return startOwnedJob(backend_.program(),args,indexes.size(),0,std::move(done),request);
}

QJsonObject firstPendingAutoBook(const QJsonObject &review) {
    for (const auto &value:review["books"].toArray()) {
        const auto row=value.toObject();
        if (row["phase"]!="complete") return row;
    }
    return {};
}

bool runQueuedSource(const QString &program,const QStringList &ownerScope,qint64 run,
                     const QJsonObject &review,QWidget *parent,QPointer<QDialog> &job,bool &uncertain) {
    const auto row=firstPendingAutoBook(review);
    const auto phase=row["phase"].toString();
    const auto missing=row["missing_source"].toArray();
    const auto fingerprint=review["fingerprint"].toString();
    const QRegularExpression hash("^[0-9a-f]{64}$");
    if (run<=0 || ownerScope.size()!=2 || !hash.match(fingerprint).hasMatch()
        || (phase!="source_scan" && phase!="source_parse")
        || missing.isEmpty() || missing.size()>32
        || row["project"].toInteger()<=0 || row["source"].toInteger()<=0) return false;
    if (QMessageBox::question(parent,"Подготовка очереди",
        "Прочитать открытое оглавление первой незавершённой книги? "
        "Запросы выполняются без входа, cookies и обхода ограничений. "
        "Используйте только разрешённые материалы.",
        QMessageBox::Yes|QMessageBox::No,QMessageBox::No)!=QMessageBox::Yes) return false;
    auto scope=ownerScope;
    scope.append(QString::number(row["project"].toInteger()));
    scope.append(QString::number(row["source"].toInteger()));
    const QJsonObject binding{{"run",run},{"expected",fingerprint}};
    const auto catalog=readReview(parent,program,scope,"--workspace-auto-source-review",
                                  {{"consent","READ_PUBLIC_SOURCE_CATALOG"},{"queue",binding}});
    const auto indexes=catalog["missing"].toArray();
    const auto blocked=catalog["blocked"].toArray();
    const auto approved=catalog["fingerprint"].toString();
    if (catalog["queue"]!=binding || catalog["source"].toObject()["id"]!=row["source"]
        || !hash.match(approved).hasMatch() || indexes.size()+blocked.size()!=missing.size()) {
        QMessageBox::warning(parent,"Авторежим","Источник, оглавление или очередь не подтверждены. Проверьте карточку книги.");
        return false;
    }
    QJsonArray ordered=indexes;
    for (const auto &index:blocked) ordered.append(index);
    if (ordered!=missing || indexes.isEmpty()) {
        QMessageBox::information(parent,"Авторежим","Первая отсутствующая глава недоступна для добавления. Существующие записи не заменяются; нужна ручная сверка.");
        return false;
    }
    const auto toc=catalog["toc"].toArray();
    QStringList details;
    for (const auto &value:indexes) {
        const auto index=value.toInteger();
        if (index<=0 || index>toc.size()) return false;
        const auto entry=toc.at(index-1).toObject();
        if (entry["index"]!=value) return false;
        details.append(QString("%1. %2").arg(index).arg(entry["title"].toString().left(160)));
    }
    QMessageBox confirm(QMessageBox::Question,"Сбор оригиналов из очереди",
        QString("Добавить %1 отсутствующих глав только для первой незавершённой книги? "
                "Заблокированных после этого диапазона: %2. Переводы и публикации не запускаются.")
            .arg(indexes.size()).arg(blocked.size()),
        QMessageBox::Yes|QMessageBox::No,parent);
    confirm.setTextFormat(Qt::PlainText);
    confirm.setDetailedText(details.join("\n"));
    confirm.setDefaultButton(QMessageBox::No);
    if (confirm.exec()!=QMessageBox::Yes) return false;
    auto args=scope;
    args.prepend("--workspace-auto-source-collect");
    const auto payload=QJsonDocument(QJsonObject{{"consent","COLLECT_APPROVED_PUBLIC_SOURCE"},
        {"expected",approved},{"indexes",indexes},{"queue",binding}}).toJson(QJsonDocument::Compact);
    CollectionDialog dialog(program,args,indexes.size(),parent,0,payload);
    job=&dialog;
    dialog.start();
    dialog.exec();
    job.clear();
    uncertain=!dialog.confirmed();
    return true;
}

bool Window::publicRecollectAvailable(const QJsonObject &source) const {
    return publicCollectionAvailable(source) && !dynamicSource(source);
}

QJsonObject Window::previewPublicChapter(const QJsonObject &source,qint64 account,qint64 project,
        qint64 chapter,const QString &revision,const QString &url,QWidget *parent) {
    if (!publicRecollectAvailable(source) || source["project_id"].toInteger()!=project ||
        account<=0 || project<=0 || chapter<=0 || revision.size()!=64 || url.isEmpty()) return {};
    const auto owners=accounts_->selectionModel()->selectedRows(0);
    if (owners.size()!=1 || owners.front().data(Qt::UserRole).toLongLong()!=account) return {};
    const auto sourceId=source["id"].toInteger();
    const auto root=QFileInfo(backend_.arguments().front()).dir().absolutePath();
    const QJsonObject request{{"consent","READ_SAVED_PUBLIC_CHAPTER"},{"chapter",chapter},{"revision",revision}};
    const auto bytes=QJsonDocument(request).toJson(QJsonDocument::Compact)+'\n';
    QProgressDialog wait("Читается сохранённый адрес главы. Запись в базу не выполняется.",
        "Остановить",0,0,parent);
    wait.setWindowModality(Qt::ApplicationModal);
    wait.setMinimumDuration(0);
    wait.setAutoClose(false);
    wait.setAutoReset(false);
    QProcess process;
    collectionActive_=true;
    collectionJob_=&wait;
    wait.show();
    process.start(backend_.program(),{"--workspace-source-recollect",root,QString::number(account),
        QString::number(project),QString::number(sourceId)});
    bool accepted=process.waitForStarted(5000) && process.write(bytes)==bytes.size();
    process.closeWriteChannel();
    QElapsedTimer timer;
    timer.start();
    QByteArray output;
    constexpr qint64 limit=2*1024*1024;
    while (accepted && process.state()!=QProcess::NotRunning) {
        process.waitForFinished(100);
        const auto part=process.readAllStandardOutput();
        process.readAllStandardError();
        if (part.size()>limit-output.size()) {accepted=false;break;}
        output+=part;
        QApplication::processEvents();
        if (wait.wasCanceled() || !wait.isVisible() || draining_ || timer.elapsed()>180000)
            accepted=false;
    }
    if (process.state()!=QProcess::NotRunning) {
        process.kill();
        process.waitForFinished(3000);
    }
    const auto tail=process.readAllStandardOutput();
    accepted=accepted && tail.size()<=limit-output.size() &&
        process.state()==QProcess::NotRunning && process.exitCode()==0 && process.exitStatus()==QProcess::NormalExit &&
        !wait.wasCanceled() && !draining_;
    collectionJob_.clear();
    collectionActive_=false;
    if (process.state()!=QProcess::NotRunning) collectionUncertain_=true;
    wait.hide();
    if (!accepted) return {};
    output+=tail;
    QJsonParseError error;
    const auto document=QJsonDocument::fromJson(output,&error);
    const auto result=document.object(),scope=result["scope"].toObject();
    const auto text=result["text"].toString();
    if (error.error!=QJsonParseError::NoError || !document.isObject() ||
        (result["status"]!="CANDIDATE" && result["status"]!="UNCHANGED") ||
        result["cache_written"]!=QJsonValue(false) || result["revision"]!=revision ||
        result["chapter"].toInteger()!=chapter || result["url"]!=url ||
        scope["account"].toInteger()!=account || scope["project"].toInteger()!=project ||
        scope["source"].toInteger()!=sourceId || !result["text"].isString() ||
        text.trimmed().isEmpty() || text.toUtf8().size()>200000 ||
        !result["warning"].isString() || !result["title"].isString()) return {};
    return result;
}
