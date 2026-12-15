//! Local Boosty accounts and manual login, never expose stored profile paths or cookies.
#include "window.h"
#include "boosty_workspace_dialog.h"
#include "rulate_driver_choice.h"
#include <QApplication>
#include <QCloseEvent>
#include <QDir>
#include <QFileInfo>
#include <QHeaderView>
#include <QInputDialog>
#include <QLineEdit>
#include <QLabel>
#include <QJsonArray>
#include <QJsonDocument>
#include <QMessageBox>
#include <QProgressDialog>
#include <QPushButton>
#include <QTableWidget>
#include <QVBoxLayout>

namespace {
class Manager final : public QDialog {
public:
    Manager(const QString &program,const QString &root,QWidget *parent)
        :QDialog(parent),program_(program),root_(root) {
        setObjectName("boosty_workspace_manager");
        setWindowTitle("Boosty — аккаунты и профили");
        resize(820,500);
        auto *layout=new QVBoxLayout(this);
        auto *hint=new QLabel("Нативные профили отделены от Python. Пароль вводится только в Chrome. "
            "Статус входа подтверждается контрольным постом; для выкладки используются части, сохранённые в карточке книги.");
        hint->setWordWrap(true);
        layout->addWidget(hint);
        table_=new QTableWidget(0,4);
        table_->setObjectName("boosty_workspace_accounts");
        table_->setSelectionMode(QAbstractItemView::SingleSelection);
        table_->setSelectionBehavior(QAbstractItemView::SelectRows);
        table_->setEditTriggers(QAbstractItemView::NoEditTriggers);
        table_->setHorizontalHeaderLabels({"Автор","ID","Нативный профиль","Уровни подписки / цена"});
        table_->horizontalHeader()->setSectionResizeMode(3,QHeaderView::Stretch);
        layout->addWidget(table_,1);
        auto *add=new QPushButton("Добавить автора и профиль");
        replace_=new QPushButton("Создать новый профиль для выбранного автора");
        login_=new QPushButton("Открыть Chrome для входа");
        verify_=new QPushButton("Проверить владельца и контрольный пост");
        levels_=new QPushButton("Синхронизировать уровни подписки");
        auto *close=new QPushButton("Закрыть");
        for (auto *button:{add,replace_,login_,verify_,levels_,close}) layout->addWidget(button);
        connect(add,&QPushButton::clicked,this,[this]{create();});
        connect(replace_,&QPushButton::clicked,this,[this]{replace();});
        connect(login_,&QPushButton::clicked,this,[this]{run("profile");});
        connect(verify_,&QPushButton::clicked,this,[this]{run("verify");});
        connect(levels_,&QPushButton::clicked,this,[this]{run("levels");});
        connect(close,&QPushButton::clicked,this,&Manager::reject);
        connect(table_,&QTableWidget::itemSelectionChanged,this,[this]{controls();});
        reload();
    }

    bool uncertain() const { return uncertain_; }
    void reject() override {
        if (job_) job_->reject();
        else if (!localBusy_) QDialog::reject();
    }
protected:
    void closeEvent(QCloseEvent *event) override {
        if (job_ || localBusy_) { reject(); event->ignore(); }
        else QDialog::closeEvent(event);
    }
private:
    QJsonObject selected() const {
        const auto row=table_->currentRow();
        return row>=0 && row<rows_.size()?rows_[row].toObject():QJsonObject{};
    }

    void controls() {
        const auto row=selected();
        const bool valid=row["id"].toInteger()>0;
        const bool native=valid && row["native_profile"].toBool();
        replace_->setEnabled(valid && !native && !uncertain_);
        for (auto *button:{login_,verify_,levels_}) button->setEnabled(native && !uncertain_);
    }

    QJsonObject call(const QJsonObject &request) {
        localBusy_=true;
        QProgressDialog wait("Локальная операция Boosty…",QString(),0,0,this);
        wait.setCancelButton(nullptr);
        wait.setWindowModality(Qt::WindowModal);
        wait.setMinimumDuration(0);
        wait.show();
        QProcess process;
        process.start(program_,{"--workspace-boosty-accounts",root_});
        if (!process.waitForStarted(5000)) { localBusy_=false; return {}; }
        const auto data=QJsonDocument(request).toJson(QJsonDocument::Compact)+'\n';
        if (process.write(data)!=data.size()) {
            process.closeWriteChannel();
            process.waitForFinished(-1);
            localBusy_=false;
            return {};
        }
        process.closeWriteChannel();
        while (process.state()!=QProcess::NotRunning) {
            process.waitForFinished(100);
            QApplication::processEvents(QEventLoop::ExcludeUserInputEvents);
        }
        localBusy_=false;
        const auto bytes=process.readAllStandardOutput();
        if (process.exitCode()!=0 || process.exitStatus()!=QProcess::NormalExit || bytes.size()>2*1024*1024) return {};
        return QJsonDocument::fromJson(bytes).object();
    }

    void reload() {
        const auto reply=call({{"action","list"}});
        if (!reply["accounts"].isArray()) {
            QMessageBox::warning(this,"Boosty","Не удалось прочитать локальные аккаунты.");
            rows_=QJsonArray{};
        } else rows_=reply["accounts"].toArray();
        table_->setRowCount(rows_.size());
        for (int i=0;i<rows_.size();++i) {
            const auto row=rows_[i].toObject();
            QStringList prices;
            for (const auto &level:row["levels"].toArray()) {
                const auto item=level.toObject();
                prices.append(item["name"].toString()+" — "+item["price"].toString());
            }
            const QStringList values{row["creator"].toString(),QString::number(row["id"].toInteger()),
                row["native_profile"].toBool()?"Создан":"Требуется новый",prices.join("; ")};
            for (int j=0;j<values.size();++j) table_->setItem(i,j,new QTableWidgetItem(values[j]));
        }
        controls();
    }

    void create() {
        bool ok=false;
        const auto creator=QInputDialog::getText(this,"Новый автор Boosty","Имя из boosty.to/имя:",QLineEdit::Normal,QString(),&ok).trimmed();
        if (!ok || creator.isEmpty()) return;
        const auto result=call({{"action","create"},{"creator",creator},{"consent","CREATE_NATIVE_BOOSTY_PROFILE"}});
        if (result["status"]!="PROFILE_CREATED")
            QMessageBox::warning(this,"Boosty","Не создано. Проверьте имя и отсутствие дубликата.");
        reload();
    }

    void replace() {
        const auto row=selected();
        if (row["id"].toInteger()<=0 || row["native_profile"].toBool()) return;
        if (QMessageBox::question(this,"Отдельный профиль",
            "Создать новый пустой профиль для этого же автора в Rust-копии базы? "
            "Старый профиль Python, части и уровни подписки останутся нетронутыми.",
            QMessageBox::Yes|QMessageBox::No,QMessageBox::No)!=QMessageBox::Yes) return;
        const auto result=call({{"action","replace"},{"account",row["id"]},{"creator",row["creator"]},
            {"expected",row["revision"]},{"consent","REPLACE_WITH_FRESH_BOOSTY_PROFILE"}});
        if (result["status"]!="PROFILE_CREATED") QMessageBox::warning(this,"Boosty","Новый профиль не подтверждён.");
        reload();
    }

    void run(const QString &action) {
        const auto row=selected();
        const auto account=row["id"].toInteger(-1);
        if (account<=0 || !row["native_profile"].toBool() || uncertain_) return;
        QJsonObject request;
        if (action=="profile") request["consent"]="OPEN_BOOSTY_PROFILE_ONLY";
        else {
            const auto evidence=chooseBoostyEvidence(this,row["creator"].toString());
            if (evidence.isEmpty()) return;
            request=boostyClock();
            request["evidence"]=evidence;
            request["consent"]=action=="verify"?"VERIFY_BOOSTY_REFERENCE_ONLY":"SYNC_VERIFIED_BOOSTY_LEVELS";
        }
        const auto driver=chooseRulateDriver(root_,this);
        if (driver.isEmpty()) return;
        const QStringList args{action=="profile"?"--workspace-boosty-profile":"--workspace-boosty-check",
            root_,QString::number(account),driver};
        runBoostyWorkspaceJob(program_,args,request,action,account,0,QJsonArray{},this,job_,uncertain_);
        if (uncertain_) { QDialog::accept(); return; }
        reload();
    }

    QString program_,root_;
    QJsonArray rows_;
    QTableWidget *table_=nullptr;
    QPushButton *replace_=nullptr,*login_=nullptr,*verify_=nullptr,*levels_=nullptr;
    QPointer<QDialog> job_;
    bool localBusy_=false,uncertain_=false;
};
}

void Window::openWorkspaceBoosty() {
    if (!workspaceRegistry_ || !loaded() || !fixtureWritable()) return;
    const auto root=QFileInfo(backend_.arguments().front()).dir().absolutePath();
    collectionActive_=true;
    Manager dialog(backend_.program(),root,this);
    collectionJob_=&dialog;
    dialog.exec();
    collectionJob_.clear();
    collectionActive_=false;
    collectionUncertain_=dialog.uncertain();
    updateRegistryActions();
}
