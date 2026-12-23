#pragma once
#include "batch_protocol.h"
#include "translation_tasks.h"
#include <QDialog>
#include <QProcess>

class QLabel;
class QProgressBar;
class QPushButton;
class QCloseEvent;

class BatchDialog final : public QDialog {
public:
    BatchDialog(const QString &program,const QStringList &arguments,const QJsonArray &chapters,
                int workers,bool resume,QWidget *parent,const QJsonArray &waves={},bool recovery=false,
                const QJsonObject &repairApproval={},int repairPrefix=-1);
    ~BatchDialog() override;
    void start();
    void setTaskObserver(TaskObserver observer) { taskObserver_=std::move(observer); }
    bool confirmed() const { return confirmed_; }
    bool cancelled() const { return cancelled_; }
    QString terminalStatus() const { return protocol_.terminalStatus(); }
    void reject() override;
protected:
    void closeEvent(QCloseEvent *event) override;
private:
    void consume();
    void event(const QJsonObject &message);
    void acceptEvent(const QJsonObject &message);
    void permitFirstSend();
    void stop();
    void fault(const QString &reason={});
    void reportTask(TaskState state,int active=0,const QString &network={});
    void complete(int code,QProcess::ExitStatus exit);
    BatchProtocol protocol_;
    QJsonArray taskChapters_;
    TaskObserver taskObserver_;
    QString taskNetwork_;
    int taskSaved_=-1;
    QProcess process_;
    QByteArray buffer_;
    QLabel *status_=nullptr;
    QProgressBar *progress_=nullptr;
    QPushButton *stop_=nullptr,*close_=nullptr,*begin_=nullptr;
    QJsonObject pendingFirst_;
    QByteArray repairApproval_;
    bool live_=false,recovery_=false,repair_=false,firstReviewed_=false;
    bool stopRequested_=false,finished_=false,faulted_=false,confirmed_=false,cancelled_=false;
};
