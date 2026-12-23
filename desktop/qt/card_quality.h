#pragma once
#include <QObject>
#include <QJsonObject>
#include <QJsonArray>
#include <QLabel>
#include <QCheckBox>
#include <QLineEdit>
#include <QPlainTextEdit>
#include "owned_read_process.h"
#include <QProgressBar>
#include <QPushButton>
#include <QTableWidget>
#include <QTabWidget>
#include <QTimer>
#include <functional>

class CardLog;

class CardQuality final : public QObject {
public:
    CardQuality(QTabWidget *tabs, const QString &backend, const QString &database,
                qint64 account, qint64 project, CardLog *log, QObject *parent);
    void setSummary(const QJsonObject &counts, qsizetype glossaryTerms);
    void invalidate();
    void setChapterAction(std::function<void(qint64,qint64)> action);
private:
    QWidget *buildConsistency();
    QWidget *buildReview();
    void start();
    void startConsistency();
    bool finishConsistency(const QJsonObject &value);
    void clearConsistency();
    void renderTerms();
    void renderEvidence();
    void abort(const QString &reason);
    void receive(int code,QProcess::ExitStatus status);
    void fail(const QString &reason);
    void setBusy(bool busy);
    void render();
    void showDetail();
    void updateChapterActions();
    void openSelectedChapter(QTableWidget *table);

    const QString backend_,database_;
    const qint64 account_,project_;
    CardLog *const log_;
    OwnedReadProcess *process_ = nullptr;
    QTimer *timeout_ = nullptr;
    bool ready_ = false, running_ = false, consistencyRunning_ = false;
    qsizetype glossaryTerms_ = 0;
    int checkedTermsChapters_ = 0, termPage_ = 0, evidencePage_ = 0;
    QJsonArray terms_;
    QTableWidget *termTable_ = nullptr, *termEvidence_ = nullptr;
    QCheckBox *termIssues_ = nullptr;
    QLineEdit *termSearch_ = nullptr;
    QPushButton *termStart_ = nullptr, *termStop_ = nullptr;
    QPushButton *termPrev_ = nullptr, *termNext_ = nullptr, *evidencePrev_ = nullptr, *evidenceNext_ = nullptr;
    QLabel *termPageLabel_ = nullptr, *evidencePageLabel_ = nullptr, *termHint_ = nullptr;
    QProgressBar *termProgress_ = nullptr;
    QString abortReason_;
    QJsonObject counts_;
    QList<QJsonObject> findings_;
    int page_ = 0;
    QLabel *termSummary_ = nullptr, *termStatus_ = nullptr, *reviewSummary_ = nullptr, *pageLabel_ = nullptr;
    QPushButton *quick_ = nullptr, *stop_ = nullptr, *prev_ = nullptr, *next_ = nullptr;
    QProgressBar *progress_ = nullptr;
    QTableWidget *reviewTable_ = nullptr;
    QPlainTextEdit *details_ = nullptr;
    QPushButton *reviewOpen_=nullptr,*evidenceOpen_=nullptr;
    std::function<void(qint64,qint64)> chapterAction_;
};
