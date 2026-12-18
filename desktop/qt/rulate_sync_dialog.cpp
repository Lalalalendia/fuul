//! Account-scoped read-only remote TOC synchronization.
#include "rulate_sync_dialog.h"
#include "window.h"
#include <QDir>
#include "rulate_driver_choice.h"
#include <QCloseEvent>
#include <QDateTime>
#include <QDialog>
#include <QFileDialog>
#include <QFileInfo>
#include <QInputDialog>
#include <QLineEdit>
#include <QJsonArray>
#include <QJsonDocument>
#include <QJsonObject>
#include <QLabel>
#include <QMessageBox>
#include <QProcess>
#include <QPushButton>
#include <QVBoxLayout>

namespace {
class SyncDialog final : public QDialog {
public:
    SyncDialog(const QString &program,const QStringList &args,qint64 project,QWidget *parent,
               const QJsonObject &recovery={},bool texts=false,bool openBook=false,bool discovery=false,bool bulk=false,qint64 catalogAccount=0,bool fullAccount=false)
        : QDialog(parent),project_(project),recovery_(recovery),texts_(texts),openBook_(openBook),discovery_(discovery),bulk_(bulk),catalogAccount_(catalogAccount),fullAccount_(fullAccount) {
        setObjectName("rulate_toc_sync_dialog");
        resize(480,180);
        setMinimumWidth(380);
        setWindowTitle(fullAccount_?"Синхронизация Rulate":catalogAccount_>0?"Импорт книг Rulate":discovery_?"Источник из свойств книги":openBook_?"Открыть Rulate":texts_?"Сбор текстов Rulate":recovery_.isEmpty()?"Оглавление Rulate":"Восстановление ID главы Rulate");
        auto *layout=new QVBoxLayout(this);
        status_=new QLabel(catalogAccount_>0?"Проверка аккаунта и списка книг…":openBook_?"Проверка аккаунта владельца книги…":"Проверка аккаунта и полного оглавления…");
        status_->setWordWrap(true);
        status_->setTextFormat(Qt::PlainText);
        layout->addWidget(status_);
        stop_=new QPushButton("Остановить");
        layout->addWidget(stop_);
        connect(stop_,&QPushButton::clicked,this,&SyncDialog::reject);
        connect(&process_,&QProcess::started,this,[this]{
            QJsonObject request{{"consent",fullAccount_?"SYNC_RULATE_ACCOUNT_CATALOG":catalogAccount_>0?"IMPORT_RULATE_ACCOUNT_BOOKS":discovery_?"DISCOVER_RULATE_SOURCE":openBook_?"OPEN_RULATE_BOOK":texts_?"SYNC_RULATE_TEXT_ONLY":
                recovery_.isEmpty()?"SYNC_RULATE_TOC_ONLY":"RECOVER_RULATE_ID_ONLY"},
                {"now",QDateTime::currentDateTime().toString("yyyy-MM-dd'T'HH:mm:ss")}};
            if (!recovery_.isEmpty()) request["recovery"]=recovery_;
            const auto payload=QJsonDocument(request).toJson(QJsonDocument::Compact)+'\n';
            if (process_.write(payload)!=payload.size()) fault();
        });
        connect(&process_,&QProcess::readyReadStandardOutput,this,[this]{consume();});
        connect(&process_,&QProcess::readyReadStandardError,this,[this]{process_.readAllStandardError();});
        connect(&process_,qOverload<int,QProcess::ExitStatus>(&QProcess::finished),
            this,[this](int code,QProcess::ExitStatus exit){finished(code,exit);});
        connect(&process_,&QProcess::errorOccurred,this,[this](QProcess::ProcessError error){
            fault();
            if (error==QProcess::FailedToStart) finished(-1,QProcess::CrashExit);
        });
        process_.start(program,args);
    }

    bool completed() const { return completed_; }
    void reject() override {
        if (closed_) { QDialog::reject(); return; }
        stopped_=true;
        status_->setText("Остановка. Ожидается закрытие браузера…");
        stop_->setEnabled(false);
        process_.closeWriteChannel();
    }
protected:
    void closeEvent(QCloseEvent *event) override {
        if (!closed_) { reject(); event->ignore(); }
        else QDialog::closeEvent(event);
    }
private:
    void fault() {
        failed_=true;
        process_.closeWriteChannel();
    }
    void consume() {
        buffer_+=process_.readAllStandardOutput();
        if (buffer_.size()>65536) { fault(); buffer_.clear(); return; }
        qsizetype end;
        while ((end=buffer_.indexOf('\n'))>=0 && !failed_) {
            const auto row=QJsonDocument::fromJson(buffer_.left(end)).object();
            buffer_.remove(0,end+1);
            if (row["event"]=="sync_toc" && !admitted_ && terminal_.isEmpty()
                && row["done"].toInteger(-1)==0 && row["total"].toInteger(-1)==1) {
                if (!stopped_) {
                    admitted_=true;
                    if (process_.write("continue\n")!=9) fault();
                }
            } else if (openBook_ && admitted_ && !opened_ && terminal_.isEmpty()
                && row["event"]=="book_opened" && row["project"].toInteger(-1)==project_) {
                opened_=true;
                status_->setText("Книга открыта в профиле владельца. Для завершения нажмите «Закрыть Chrome» здесь.");
                stop_->setText("Закрыть Chrome");
            } else if (fullAccount_ && admitted_ && terminal_.isEmpty()
                && row["event"]=="account_sync_progress" && row["account"].toInteger()==catalogAccount_) {
                const auto stage=row["stage"].toString();
                const auto done=row["done"].toInteger(-1), total=row["total"].toInteger(-1);
                if ((stage!="rulate" && stage!="sources" && stage!="source_toc" && stage!="stats") || done<0 || total<=done
                    || row["project"].toInteger()<=0) { fault(); return; }
                if (!stopped_) status_->setText(QString("%1: %2/%3 (проект #%4)")
                    .arg(stage=="rulate"?"Оглавления и метаданные":stage=="sources"?"Ссылки на оригиналы":stage=="source_toc"?"Оглавления исходных сайтов":"Статистика")
                    .arg(done+1).arg(total).arg(row["project"].toInteger()));
            } else if (row["event"]=="sync_finished" && terminal_.isEmpty()
                && row["project"].toInteger(-1)==project_) terminal_=row;
            else fault();
        }
    }
    QString authError() const {
        if (terminal_["status"]!="AUTH_BLOCKED") return {};
        const auto reason=terminal_["reason"].toString();
        if (reason=="PROFILE_UNAVAILABLE")
            return "Не удалось открыть сохранённый профиль владельца книги. Проверьте путь к профилю и ChromeDriver. Ничего не изменено.";
        if (reason=="BROWSER_UNAVAILABLE")
            return "Chrome не смог открыть сохранённый профиль. Проверьте, не занят ли он другой программой, и совместимость драйвера.";
        if (reason=="WRONG_ACCOUNT")
            return "В сохранённом профиле открыт другой аккаунт Rulate. Войдите в аккаунт владельца книги через кнопку авторизации. Сбор не начинался.";
        if (reason=="AUTH_REQUIRED")
            return "Авторизация владельца книги не подтверждена. Откройте его профиль через кнопку авторизации и проверьте вход на Rulate. Сбор не начинался.";
        if (reason=="AUTH_CHECK_UNAVAILABLE")
            return "Не удалось проверить авторизацию на Rulate. Проверьте доступность сайта и повторите. Сбор не начинался.";
        if (reason=="CANCELLED") return "Операция остановлена до сбора данных.";
        return "Проверка авторизации не пройдена. Сбор не начинался.";
    }
    void showFullAccount(bool ok,const QJsonObject &result) {
        const auto total=result["total_projects"].toInteger(-1);
        const auto tocs=result["toc_done"].toInteger(-1);
        const auto sources=result["sources_done"].toInteger(-1);
        const auto originalsDone=result["source_projects_done"].toInteger(-1);
        const auto statsDone=result["stats_done"].toInteger(-1);
        const auto originals=result["originals"].toObject();
        const auto state=result["status"].toString();
        const bool valid=ok && result["mode"]=="account_rulate_sync"
            && result["account_id"].toInteger()==catalogAccount_
            && total>=0 && tocs>=0 && tocs<=total && sources>=0 && sources<=total
            && originalsDone>=0 && originalsDone<=total && originals["updated"].toInteger(-1)>=0
            && statsDone>=0 && statsDone<=total && result["stats_rows"].toInteger(-1)>=0
            && result["added"].toInteger(-1)>=0
            && (state=="FINISHED" || state=="STOPPED" || state=="REVIEW_REQUIRED");
        completed_=valid && state=="FINISHED" && tocs==total && sources==total && originalsDone==total && statsDone==total;
        if (!valid) {
            status_->setText("Синхронизация не подтверждена. Уже записанные данные сохранены. Проверьте профиль и повторите.");
            return;
        }
        QString message=QString("Добавлено книг: %1. Оглавления: %2/%3. Оригиналы: %4/%3. %5")
            .arg(result["added"].toInteger()).arg(tocs).arg(total).arg(sources)
            .arg(completed_?"Этапы Rulate завершены.":state=="STOPPED"?"Остановлено.":"Требуется проверка.");
        if (!completed_ && result["failed_project"].toInteger()>0)
            message+=QString(" Проект #%1, этап %2.").arg(result["failed_project"].toInteger())
                .arg(result["failed_stage"]=="rulate"?"оглавление":result["failed_stage"]=="sources"?"оригинал":result["failed_stage"]=="source_toc"?"TOC источника":"статистика");
        message+=QString(" Источников обновлено: %1; новых строк: %2; неподдерживаемых: %3; внешних: %4; без источника: %5.")
            .arg(originals["updated"].toInteger()).arg(originals["added_chapters"].toInteger())
            .arg(originals["unsupported"].toInteger()).arg(originals["external"].toInteger()).arg(originals["no_source"].toInteger());
        message+=QString(" Статистика: %1/%2 книг, %3 дневных записей.").arg(statsDone).arg(total).arg(result["stats_rows"].toInteger());
        status_->setText(message);
    }

    void finished(int code,QProcess::ExitStatus exit) {
        consume();
        closed_=true;
        const auto result=terminal_["result"].toObject();
        const auto count=result["chapters"].toInteger(-1);
        const bool ok=!failed_ && buffer_.isEmpty() && code==0
            && exit==QProcess::NormalExit && admitted_ && terminal_["status"]=="SETTLED";
        const auto auth=authError();
        if (!failed_ && buffer_.isEmpty() && code==0 && exit==QProcess::NormalExit
            && admitted_ && !auth.isEmpty()) {
            status_->setText(auth);
        } else if (fullAccount_) {
            showFullAccount(ok,result);
        } else if (catalogAccount_>0) {
            completed_=ok && result["mode"]=="account_catalog" && result["account_id"].toInteger()==catalogAccount_
                && result["observed"].toInteger()>0 && result["added"].toInteger(-1)>=0
                && result["existing"].toInteger(-1)>=0 && result["foreign"].toInteger(-1)>=0
                && result["added"].toInteger()+result["existing"].toInteger()+result["foreign"].toInteger()==result["observed"].toInteger();
            status_->setText(completed_?QString("Найдено: %1. Добавлено: %2. Уже есть: %3. Чужие/непривязанные: %4. "
                "Импортированы только подтверждённые строки текущей таблицы; полнота списка не гарантируется. "
                "Существующие проекты не изменены.")
                .arg(result["observed"].toInteger()).arg(result["added"].toInteger())
                .arg(result["existing"].toInteger()).arg(result["foreign"].toInteger()):
                QString("Импорт не подтверждён. Проверьте авторизацию и список книг в статистике."));
        } else if (discovery_) {
            completed_=ok && !stopped_ && result["mode"]=="discovery"
                && (result["status"]=="found" || result["status"]=="empty_source");
            status_->setText(completed_?(result["status"]=="found"?
                "Оригинал найден: "+result["url"].toString():QString("В свойствах книги ссылка отсутствует.")):
                QString("Поле оригинала недоступно. Предыдущие данные не изменены."));
        } else if (openBook_) {
            status_->setText(ok && opened_ && result["mode"]=="open" ?
                "Браузер закрыт. Автоматические изменения книги не выполнялись." :
                "Открытие книги не подтверждено. Проверьте сохранённый профиль и браузер.");
        } else if (!recovery_.isEmpty()) {
            const bool recovered=ok && result["recovered"]==recovery_["remote"]
                && result["chapter_index"]==recovery_["index"]
                && result["published"]==QJsonValue(false) && result["remote_writes"].toInteger(-1)==0;
            status_->setText(recovered?"ID восстановлен. Текст не отправлялся. Проверьте план и отдельно подтвердите продолжение.":
                "Восстановление не подтверждено. Проверьте локальный журнал, синхронизацию, ID и текст главы.");
        } else if (texts_) {
            const auto outcome=result["status"].toString();
            const auto done=result["done"].toInteger(-1);
            const auto attempted=result["attempted"].toInteger(-1);
            const bool read=ok && result["mode"]=="text" && result["project_id"].toInteger()==project_
                && done>=0 && attempted>=done && (outcome=="FINISHED" || outcome=="STOPPED" || outcome=="REVIEW_REQUIRED");
            completed_=read && !stopped_ && outcome=="FINISHED";
            status_->setText(read?QString("Сохранено новых текстов: %1 из %2. %3")
                .arg(done).arg(attempted).arg(outcome=="FINISHED"?"Сбор завершён.":
                    outcome=="STOPPED"?"Остановлено.":"Требуется проверка."):
                "Сбор не подтверждён. Уже сохранённые тексты остаются в локальной базе.");
        } else {
            const bool synced=ok && count>=0 && result["removed"].isArray()
                && result["removed"].toArray().isEmpty() && result["released"].toInteger(-1)==0;
            completed_=synced && !stopped_;
            status_->setText(synced?QString("Оглавление обновлено. Глав: %1. Ничего не удалено.").arg(count):
                "Сверка не подтверждена. Проверьте аккаунт и профиль, полноту оглавления и локальные данные. "
                "Автоматическое удаление отключено.");
        }
        stop_->setText("Закрыть");
        stop_->setEnabled(true);
        if (bulk_ && completed_) QDialog::accept();
    }
    qint64 project_;
    QProcess process_;
    QByteArray buffer_;
    QJsonObject terminal_,recovery_;
    QLabel *status_=nullptr;
    QPushButton *stop_=nullptr;
    bool texts_=false,openBook_=false,opened_=false,discovery_=false,bulk_=false,completed_=false;
    qint64 catalogAccount_=0;
    bool fullAccount_=false;
    bool closed_=false,failed_=false,stopped_=false,admitted_=false;
};
}

bool runRulateTocSync(const QString &program,const QStringList &scope,qint64 project,QWidget *parent) {
    if (program.isEmpty() || scope.size()!=3 || project<=0) return false;
    if (QMessageBox::question(parent,"Синхронизация Rulate",
        "Прочитать оглавление выбранной книги через сохранённый аккаунт и обновить локальный список? "
        "Главы на сайте не изменяются. Удаление локальных записей запрещено.",
        QMessageBox::Yes|QMessageBox::No,QMessageBox::No)!=QMessageBox::Yes) return false;
    const auto driver=chooseRulateDriver(scope.front(),parent);
    if (driver.isEmpty()) return false;
    auto args=scope;
    args.prepend("--rulate-sync-toc");
    args.append(driver);
    SyncDialog dialog(program,args,project,parent);
    dialog.exec();
    return true;
}

bool runRulateReceiptRecovery(const QString &program,const QStringList &scope,qint64 project,
                             qint64 source,qint64 index,bool paid,bool delayed,QWidget *parent) {
    if (program.isEmpty() || scope.size()!=3 || project<=0 || source<=0 || index<=0) return false;
    bool ok=false;
    const auto text=QInputDialog::getText(parent,"Восстановление ID главы",
        QString("После синхронизации оглавления откройте нужную главу на Rulate.\n"
                "Для исходной главы №%1 введите числовой ID существующей главы (не её номер).")
            .arg(index),QLineEdit::Normal,QString(),&ok);
    if (!ok) return false;
    const auto id=text.trimmed().toLongLong(&ok);
    if (!ok || id<=0 || QString::number(id)!=text.trimmed()) {
        QMessageBox::warning(parent,"Rulate","Требуется положительный числовой ID главы.");
        return false;
    }
    if (QMessageBox::question(parent,"Подтвердить восстановление",
        QString("Глава №%1, существующий ID %2. Доступ: %3. Отложенная: %4.\n"
                "Проверить аккаунт, оглавление, название и текст. Сохранить только локальный ID "
                "при совпадении. Новая глава не создаётся, текст на сайт не отправляется.")
            .arg(index).arg(id).arg(paid?"Подписка":"Бесплатно").arg(delayed?"Да":"Нет"),
        QMessageBox::Yes|QMessageBox::No,QMessageBox::No)!=QMessageBox::Yes) return false;
    const auto driver=chooseRulateDriver(scope.front(),parent);
    if (driver.isEmpty()) return false;
    auto args=scope;
    args.prepend("--rulate-sync-toc");
    args.append(driver);
    const QJsonObject recovery{{"source",source},{"index",index},{"remote",id},{"paid",paid},{"delayed",delayed}};
    SyncDialog dialog(program,args,project,parent,recovery);
    dialog.exec();
    return true;
}

bool Window::syncWorkspaceRulate(qint64 account,qint64 project,bool texts,QWidget *parent,bool openBook,bool discovery) {
    if (!workspacePublicationMode() || !fixtureWritable() || !loaded() || fixtureMode_
        || account<=0 || project<=0) return false;
    const auto owners=accounts_->selectionModel()->selectedRows(0);
    if (owners.size()!=1 || owners.front().data(Qt::UserRole).toLongLong()!=account) return false;
    const QDir root=QFileInfo(backend_.arguments().front()).dir();
    if (!openBook && QMessageBox::question(parent,"Rulate",discovery?
        "Прочитать ссылку на оригинал и альтернативные названия в свойствах книги? Книга на сайте не изменяется.":texts?
        "Обновить оглавление и собрать только отсутствующие тексты с сайта через выбранный аккаунт?":
        "Обновить оглавление выбранной книги? Главы на сайте не изменяются.",
        QMessageBox::Yes|QMessageBox::No,QMessageBox::No)!=QMessageBox::Yes) return false;
    const auto driver=chooseRulateDriver(root.absolutePath(),parent);
    if (driver.isEmpty()) return false;
    const QStringList args{"--rulate-sync-toc",root.absolutePath(),QString::number(account),
        QString::number(project),driver};
    collectionActive_=true;
    SyncDialog dialog(backend_.program(),args,project,parent,{},texts,openBook,discovery);
    collectionJob_=&dialog;
    dialog.exec();
    collectionJob_.clear();
    collectionActive_=false;
    return true;
}

// One admitted account, one driver selection, one browser job at a time.
// A cancelled/uncertain result stops the entire batch instead of silently
// advancing to the next project. Each job independently checks the live ID.
void Window::bulkRulate(bool texts,bool discovery,bool allVisible,bool allAccount) {
    if (!workspaceRegistry_ || !workspacePublicationMode() || !fixtureWritable()
        || !loaded() || fixtureMode_ || !projects_->isEnabled()) return;
    const auto owners=accounts_->selectionModel()->selectedRows(0);
    if (owners.size()!=1) return;
    const auto account=owners.front().data(Qt::UserRole).toLongLong();
    if (account<=0) return;
    QList<qint64> ids;
    QModelIndexList rows;
    if (allAccount) {
        const auto report=accountReport(account,"stats");
        if (!report["rows"].isArray()) return;
        for (const auto &entry:report["rows"].toArray()) {
            const auto row=entry.toObject();
            const auto id=row["project_id"].toInteger();
            if (id>0 && row["rulate_book_id"].toInteger()>0 && !ids.contains(id)) ids.append(id);
        }
    } else if (allVisible) {
        for (int i=0;i<projectModel_->rowCount();++i) rows.append(projectModel_->index(i,0));
    } else rows=projects_->selectionModel()->selectedRows(0);
    for (const auto &row:rows) {
        const auto id=row.data(Qt::UserRole).toLongLong();
        if (id>0 && row.data(Qt::UserRole+1).toBool() && !ids.contains(id)) ids.append(id);
    }
    if (ids.isEmpty()) return;
    const auto action=discovery?"Прочитать свойства и ссылки на оригиналы":texts?
        "Собрать отсутствующие тексты":"Обновить оглавления, жанры и теги";
    if (QMessageBox::question(this,"Пакетная работа Rulate",
        QString("%1: %2 книг. %3. Данные на сайте не изменяются. "
                "Операция остановится при первой ошибке или отмене.")
            .arg(action).arg(ids.size()).arg(allAccount?"Все книги аккаунта":allVisible?"Все книги текущего фильтра":"Только выделенные книги"),
        QMessageBox::Yes|QMessageBox::No,QMessageBox::No)!=QMessageBox::Yes) return;
    const QDir root=QFileInfo(backend_.arguments().front()).dir();
    const auto driver=chooseRulateDriver(root.absolutePath(),this);
    if (driver.isEmpty()) return;
    collectionActive_=true;
    updateCounters();
    int finished=0;
    for (const auto project:ids) {
        const QStringList args{"--rulate-sync-toc",root.absolutePath(),QString::number(account),
            QString::number(project),driver};
        SyncDialog dialog(backend_.program(),args,project,this,{},texts,false,discovery,true);
        dialog.setWindowTitle(QString("%1 — книга %2/%3 (проект #%4)")
            .arg(action).arg(finished+1).arg(ids.size()).arg(project));
        collectionJob_=&dialog;
        dialog.exec();
        collectionJob_.clear();
        if (!dialog.completed()) break;
        ++finished;
    }
    collectionActive_=false;
    QMessageBox::information(this,"Пакетная работа Rulate",
        QString("Подтверждённо завершено книг: %1/%2. %3")
            .arg(finished).arg(ids.size()).arg(finished==ids.size()?"Готово.":
                "Остановлено. Остальные книги не обрабатывались."));
    choose();
}

void Window::importRulateAccountBooks(bool full) {
    if (!workspaceRegistry_ || !workspacePublicationMode() || !fixtureWritable()
        || !loaded() || fixtureMode_ || !projects_->isEnabled()) return;
    const auto owners=accounts_->selectionModel()->selectedRows(0);
    if (owners.size()!=1) return;
    const auto account=owners.front().data(Qt::UserRole).toLongLong();
    if (account<=0) return;
    const QString message=full?
        "Импортировать новые книги, обновить оглавления и метаданные всех книг аккаунта "
        "(включая архив), затем прочитать ссылки на оригиналы? Все этапы выполняются "
        "в одном Chrome-профиле. Остановка при первой ошибке. "
        "Поддерживаемые оригиналы получат оглавление без загрузки текстов. Внешние каталоги и неподдерживаемые сайты пропускаются. Статистика: вся история впервые, месяц при повторном сборе. "
        "Список новых книг ограничен текущей таблицей статистики.":
        "Добавить новые книги из таблицы статистики выбранного Rulate-аккаунта? "
        "Существующие проекты, переводы и владельцы не изменяются. "
        "При ограниченном периоде или пагинации список может быть неполным.";
    if (QMessageBox::question(this,full?"Синхронизация Rulate":"Импорт книг",message,
        QMessageBox::Yes|QMessageBox::No,QMessageBox::No)!=QMessageBox::Yes) return;
    const QDir root=QFileInfo(backend_.arguments().front()).dir();
    const auto driver=chooseRulateDriver(root.absolutePath(),this);
    if (driver.isEmpty()) return;
    const QStringList args{"--rulate-import-books",root.absolutePath(),QString::number(account),driver};
    collectionActive_=true;
    updateCounters();
    SyncDialog dialog(backend_.program(),args,0,this,{},false,false,false,false,account,full);
    collectionJob_=&dialog;
    dialog.exec();
    collectionJob_.clear();
    collectionActive_=false;
    // Reread both the account counts and projects, even if a browser close
    // failed after local persistence. Never fabricate a success receipt.
    registryAccount_=account;
    busy_=true;
    updateCounters();
    send({{"op","accounts"}});
}
