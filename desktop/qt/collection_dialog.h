#pragma once
#include <QDialog>
#include "translation_tasks.h"
#include <QJsonObject>
#include <QList>
#include <QProcess>

class QLabel;
class QProgressBar;
class QPushButton;
class QCloseEvent;

// One explicitly admitted child, one ordered acknowledgement stream.
// Never report success from a progress event or kill a running job on Stop.
class CollectionDialog final : public QDialog {
public:
    CollectionDialog(const QString &program,const QStringList &arguments,int total,QWidget *parent,
                     qint64 translationChapter=0,const QByteArray &initialInput={});
    ~CollectionDialog() override;
    void start();
    void setTaskObserver(TaskObserver observer) { taskObserver_=std::move(observer); }
    bool confirmed() const { return confirmed_; }
    bool cancelled() const { return cancelled_; }
    QByteArray fixtureDiagnostic() const;
    void reject() override;

protected:
    void closeEvent(QCloseEvent *event) override;

private:
    void consume();
    void event(const QJsonObject &message);
    void fault();
    void reportTranslationTask(TaskState state,const QString &network,int saved=0);
    TaskObserver taskObserver_;
    void requestStop();
    void complete(int code,QProcess::ExitStatus exit);
    void renderTerminal();
    bool translationReceipt(bool receipt);
    void publicEvent(const QJsonObject &message);
    bool publicReceipt(bool receipt);
    void renderPublicTerminal();
    QProcess process_;
    QByteArray buffer_, errors_;
    int exitCode_ = -1;
    QProcess::ExitStatus exitStatus_ = QProcess::CrashExit;
    QJsonObject terminal_;
    QLabel *status_ = nullptr;
    QProgressBar *progress_ = nullptr;
    QPushButton *stop_ = nullptr, *close_ = nullptr;
    int total_, last_ = -1;
    const qint64 translationChapter_;
    const bool liveTranslation_;
    const bool publicSource_;
    const qint64 sourceId_;
    QList<qint64> sourceIndexes_;
    bool stopRequested_ = false, stopSent_ = false, commitAdmitted_ = false;
    bool faulted_ = false, finished_ = false, confirmed_ = false, cancelled_ = false;
};
