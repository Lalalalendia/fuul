#pragma once
#include <QDialog>
#include "translation_tasks.h"
#include <QJsonObject>
#include <QProcess>
#include <QByteArray>

class QLabel;
class QPushButton;
class QCloseEvent;

class GlossaryGenerationJob final : public QDialog {
public:
    GlossaryGenerationJob(const QString &program,const QStringList &args,const QJsonObject &plan,QWidget *parent);
    ~GlossaryGenerationJob() override;
    void start();
    void setTaskObserver(TaskObserver observer) { taskObserver_=std::move(observer); }
    void reject() override;
    bool confirmed() const { return confirmed_; }
    QJsonObject receipt() const { return receipt_; }
protected:
    void closeEvent(QCloseEvent *event) override;
private:
    void consume();
    void acceptEvent(const QJsonObject &message);
    void permit(bool send);
    void stop();
    void fault();
    void reportTask(TaskState state,const QString &network,int used=-1);
    TaskObserver taskObserver_;
    void complete(int code,QProcess::ExitStatus exit);
    QProcess process_;
    QByteArray input_, buffer_;
    QJsonObject receipt_;
    QString jobId_;
    int budget_=0, allowed_=0;
    bool pending_=false, stopping_=false, finished_=false, faulted_=false, confirmed_=false;
    QLabel *status_=nullptr;
    QPushButton *send_=nullptr,*stop_=nullptr,*close_=nullptr;
};
