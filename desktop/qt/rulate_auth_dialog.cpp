//! Ordinary manual login only; never submit a publication.
#include "window.h"
#include "rulate_driver_choice.h"
#include <QDialogButtonBox>
#include <QDir>
#include <QFileDialog>
#include <QFileInfo>
#include <QFormLayout>
#include <QHBoxLayout>
#include <QJsonDocument>
#include <QLineEdit>
#include <QVBoxLayout>

namespace {
class AuthDialog final : public QDialog {
public:
    AuthDialog(const QString &program,const QString &root,qint64 account,
               const QString &login,QWidget *parent)
        : QDialog(parent),program_(program),root_(root),account_(account) {
        setObjectName("rulate_auth_dialog");
        setWindowTitle("Вход в Rulate");
        resize(620,260);
        auto *layout=new QVBoxLayout(this);
        auto *hint=new QLabel("Аккаунт: "+login+
             "\nПри первом входе выберите доверенный ChromeDriver, совместимый с установленным Chrome. "
            "Если сохранённый профиль Python найден, откроется он без копирования. "
            "Повторный вход нужен только при истёкшей сессии. Введите пароль только на сайте Rulate. "
            "FUUL проверит ID вошедшего пользователя и закроет Chrome после входа. "
            "Максимальное ожидание — 15 минут.");
        hint->setWordWrap(true);
        hint->setTextFormat(Qt::PlainText);
        layout->addWidget(hint);
        auto *row=new QHBoxLayout;
        driver_=new QLineEdit;
        driver_->setObjectName("rulate_auth_driver");
        driver_->setPlaceholderText("Абсолютный путь к ChromeDriver");
        const auto approved=approvedRulateDriver(root_);
        driver_->setText(approved.isEmpty() ? suggestedRulateDriver() : approved);
        auto *browse=new QPushButton("Обзор…");
        row->addWidget(driver_,1);
        row->addWidget(browse);
        layout->addLayout(row);
        status_=new QLabel("Вход не начат.");
        status_->setWordWrap(true);
        layout->addWidget(status_);
        begin_=new QPushButton("Открыть Chrome");
        begin_->setObjectName("rulate_auth_begin");
        auto *cancel=new QPushButton("Отмена");
        cancel->setObjectName("rulate_auth_cancel");
        layout->addWidget(begin_);
        layout->addWidget(cancel);
        connect(browse,&QPushButton::clicked,this,[this]{
            const auto path=QFileDialog::getOpenFileName(this,"Выберите доверенный ChromeDriver");
            if (!path.isEmpty()) driver_->setText(path);
        });
        connect(begin_,&QPushButton::clicked,this,[this,browse]{
            const auto selected=driver_->text().trimmed();
            if (!rememberRulateDriver(root_,selected)) {
                status_->setText("Укажите доверенный исполняемый ChromeDriver.");
                return;
            }
            const auto approved=approvedRulateDriver(root_);
            if (approved.isEmpty()) {
                status_->setText("Файл драйвера изменился или недоступен.");
                return;
            }
            begin_->setEnabled(false);
            browse->setEnabled(false);
            driver_->setEnabled(false);
            running_=true;
            status_->setText("Запуск Chrome. Войдите в выбранный аккаунт.");
            process_.start(program_,{"--rulate-auth",root_,QString::number(account_),approved});
        });
        connect(cancel,&QPushButton::clicked,this,&AuthDialog::reject);
        connect(&process_,&QProcess::readyReadStandardOutput,this,[this]{consume();});
        connect(&process_,&QProcess::readyReadStandardError,this,[this]{process_.readAllStandardError();});
        connect(&process_,qOverload<int,QProcess::ExitStatus>(&QProcess::finished),
            this,[this](int code,QProcess::ExitStatus exit){
                consume();
                running_=false;
                if (code==0 && exit==QProcess::NormalExit && confirmed_ && !cancelled_) accept();
                else status_->setText(cancelled_?"Вход остановлен. Нажмите «Отмена» для закрытия.":
                    "Вход не подтверждён. Проверьте драйвер, аккаунт и состояние браузерного профиля.");
            });
        connect(&process_,&QProcess::errorOccurred,this,[this](QProcess::ProcessError error){
            if (error==QProcess::FailedToStart) {
                running_=false;
                status_->setText("Не удалось запустить помощник авторизации.");
            }
        });
    }
    void reject() override {
        if (!running_) { QDialog::reject(); return; }
        cancelled_=true;
        status_->setText("Остановка: ожидаем штатного закрытия браузера…");
        process_.closeWriteChannel();
    }
private:
    void consume() {
        while (process_.canReadLine()) {
            const auto line=process_.readLine(4096);
            const auto obj=QJsonDocument::fromJson(line).object();
            if (obj["event"]=="wrong_account" && !cancelled_)
                status_->setText("В Chrome открыт другой аккаунт. Выйдите из него и войдите в выбранный.");
            if (obj["event"]=="authorized" && obj["account"].toInteger()==account_
                && obj["site_user"].toInteger()>0) confirmed_=true;
        }
    }
    QString program_,root_;
    qint64 account_;
    QProcess process_;
    QLineEdit *driver_=nullptr;
    QLabel *status_=nullptr;
    QPushButton *begin_=nullptr;
    bool running_=false,cancelled_=false,confirmed_=false;
};
}

void Window::authorizeRulate() {
    if (!workspaceRegistry_ || !managedProfile_ || !loaded() || !fixtureWritable()
        || !projects_->isEnabled()) return;
    const auto owners=accounts_->selectionModel()->selectedRows(0);
    if (owners.size()!=1) return;
    const auto account=owners.front().data(Qt::UserRole).toLongLong();
    if (account<=0) return;
    const auto login=accountModel_->index(owners.front().row(),1).data().toString();
    const auto root=QFileInfo(backend_.arguments().front()).absolutePath();
    registryOperation_="rulate_auth";
    updateRegistryActions();
    AuthDialog dialog(backend_.program(),root,account,login,this);
    const auto result=dialog.exec();
    registryOperation_.clear();
    updateRegistryActions();
    if (result==QDialog::Accepted && !failed_ && !draining_) {
        registryAccount_=account;
        busy_=true;
        ++epoch_;
        send({{"op","accounts"}});
    }
}
