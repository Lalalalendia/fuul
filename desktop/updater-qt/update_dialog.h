#pragma once
#include <QDialog>
#include <QElapsedTimer>
#include <QJsonObject>
#include <QProcess>
#include <QTimer>

class QLabel;
class QProgressBar;
class QPushButton;
class QCloseEvent;

class UpdateDialog final : public QDialog {
public:
    explicit UpdateDialog(const QString &backend, QWidget *parent = nullptr, bool automatic = false);
    void openManually();
    bool closing() const { return closing_; }
    ~UpdateDialog() override;
    QString stateName() const { return state_; }
    bool bridgeReady() const { return ready_; }
    bool bridgeStopped() const { return process_.state() == QProcess::NotRunning; }
    bool cleanClose() const { return cleanClose_; }

protected:
    void closeEvent(QCloseEvent *event) override;

private:
    void buildView();
    void render();
    bool applyStatus(const QJsonObject &reply);
    void send(const QString &operation);
    void receive();
    void fail(const QString &message);
    void finished(int exitCode, QProcess::ExitStatus exitStatus);
    void tick();
    void advanceAutomatic();

    QProcess process_;
    QTimer poll_;
    QElapsedTimer deadline_;
    QByteArray incoming_;
    int nextId_ = 1;
    int waitingId_ = 0;
    QString waitingOp_;
    QString state_ = QStringLiteral("connecting");
    QString current_;
    QString offered_;
    QString error_;
    qint64 done_ = 0;
    qint64 total_ = 0;
    bool ready_ = false;
    bool channelReady_ = false;
    bool installSupported_ = false;
    bool closing_ = false;
    bool closeAcknowledged_ = false;
    bool cleanClose_ = false;
    bool failed_ = false;
    bool automatic_ = false;
    bool automaticStarted_ = false;

    QLabel *version_ = nullptr;
    QLabel *status_ = nullptr;
    QLabel *details_ = nullptr;
    QProgressBar *progress_ = nullptr;
    QPushButton *check_ = nullptr;
    QPushButton *download_ = nullptr;
    QPushButton *cancel_ = nullptr;
    QPushButton *discard_ = nullptr;
    QPushButton *install_ = nullptr;
    QPushButton *close_ = nullptr;
};

int runUpdateReferenceTest(UpdateDialog &dialog, const QString &output);
