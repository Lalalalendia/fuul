#pragma once
#include <QDialog>
#include <QJsonObject>
#include <QLabel>
#include <QPlainTextEdit>
#include "owned_read_process.h"
#include <QPushButton>
#include <QTextBrowser>
#include <QTimer>

class Window;

class ChapterDialog final : public QDialog {
public:
    ChapterDialog(const QString &backend,const QString &database,qint64 account,qint64 project,
                  qint64 source,qint64 chapter,QList<qint64> indexes,Window *host,QWidget *parent,
                  const QJsonObject &sourceInfo={});
    ~ChapterDialog() override;
    bool changed() const { return changed_; }
    void accept() override;
    void reject() override;
private:
    void buildSource();
    void buildRulate();
    void load(qint64 chapter);
    void receive(int code,QProcess::ExitStatus status);
    void failure();
    void showSource(const QJsonObject &value);
    void showRulate(const QJsonObject &value);
    void updateControls();
    void navigate(int delta);
    void saveCopy(qint64 next = 0,bool close = false);
    bool confirmLeave(qint64 next,bool close);
    void exportText();
    void recollect();

    const QString backend_,database_;
    const qint64 account_,project_,source_;
    const QList<qint64> indexes_;
    const QJsonObject sourceInfo_;
    Window *const host_;
    qint64 chapter_;
    OwnedReadProcess process_;
    QTimer timeout_;
    QJsonObject row_;
    QString revision_;
    bool ready_=false,saving_=false,changed_=false,writable_=false;
    QLabel *title_=nullptr,*meta_=nullptr,*status_=nullptr;
    QPlainTextEdit *editor_=nullptr;
    QTextBrowser *browser_=nullptr;
    QPushButton *prev_=nullptr,*next_=nullptr,*save_=nullptr,*reset_=nullptr,*export_=nullptr,*close_=nullptr,*recollect_=nullptr;
};
