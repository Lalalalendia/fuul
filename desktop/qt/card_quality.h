#pragma once
#include <QObject>
#include <QJsonObject>
#include <QJsonArray>
#include <QLabel>
#include <QPlainTextEdit>
#include "owned_read_process.h"
#include <QProgressBar>
#include <QPushButton>
#include <QTableWidget>
#include <QTabWidget>
#include <QTimer>

class CardLog;

class CardQuality final : public QObject {
public:
    CardQuality(QTabWidget *tabs, const QString &backend, const QString &database,
                qint64 account, qint64 project, CardLog *log, QObject *parent);
    void setSummary(const QJsonObject &counts, qsizetype glossaryTerms);
    void invalidate();
private:
    QWidget *buildConsistency();
    QWidget *buildReview();
    void start();
    void abort(const QString &reason);
    void receive(int code,QProcess::ExitStatus status);
    void fail(const QString &reason);
    void setBusy(bool busy);
    void render();
    void showDetail();

    const QString backend_,database_;
    const qint64 account_,project_;
    CardLog *const log_;
    OwnedReadProcess *process_ = nullptr;
    QTimer *timeout_ = nullptr;
    bool ready_ = false, running_ = false;
    QString abortReason_;
    QJsonObject counts_;
    QList<QJsonObject> findings_;
    int page_ = 0;
    QLabel *termSummary_ = nullptr, *termStatus_ = nullptr, *reviewSummary_ = nullptr, *pageLabel_ = nullptr;
    QPushButton *quick_ = nullptr, *stop_ = nullptr, *prev_ = nullptr, *next_ = nullptr;
    QProgressBar *progress_ = nullptr;
    QTableWidget *reviewTable_ = nullptr;
    QPlainTextEdit *details_ = nullptr;
};
