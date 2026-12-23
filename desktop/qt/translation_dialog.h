#pragma once
#include <QDialog>
#include <QJsonArray>
#include <QJsonObject>
#include <QLabel>
#include <QLineEdit>
#include <QListWidget>
#include <QPlainTextEdit>
#include "owned_read_process.h"
#include <QPushButton>
#include <QTableWidget>
#include <QTabWidget>
#include <QTextEdit>
#include <QTimer>
#include <QCheckBox>

class Window;

class TranslationDialog final : public QDialog {
public:
    TranslationDialog(const QString &backend,const QString &database,qint64 account,qint64 project,
                      qint64 source,qint64 initial,const QJsonArray &chapters,Window *host,QWidget *parent);
    ~TranslationDialog() override;
    bool changed() const { return changed_; }
    void reject() override;
    void accept() override;
private:
    void build();
    QWidget *buildToc(const QJsonArray &chapters);
    QWidget *buildEditor();
    QWidget *buildQc();
    QWidget *buildRich();
    void select(int row);
    bool discardChanges();
    void load(int row);
    void receive(int code,QProcess::ExitStatus status);
    void failure();
    void show(const QJsonObject &value);
    void save();
    void updateControls();
    void materialize();
    void setCanonical(QString html);
    void onRichChanged();
    void onCodeChanged();
    void exportFile(bool html);
    void findForeign(bool backwards=false);
    void showQc();
    void findLiteral(bool backwards=false);
    void replaceLiteral(bool all);
    void updateFindControls();
    void startBookQc();
    void stopBookQc(const QString &reason);
    void receiveBookQc(int code,QProcess::ExitStatus status);
    void clearBookQc();
    void aliceSelection();

    const QString backend_,database_;
    const qint64 account_,project_,source_;
    const QJsonArray chapters_;
    Window *const host_;
    qint64 chapter_=0;
    int row_=-1;
    OwnedReadProcess reader_;
    QTimer timeout_;
    OwnedReadProcess bookReader_;
    QTimer bookTimeout_;
    bool bookRunning_=false;
    QString bookAbort_;
    QString html_,revision_;
    QJsonObject chapterData_;
    bool writable_=false,ready_=false,saving_=false,dirty_=false,changed_=false,syncing_=false;
    QTableWidget *toc_=nullptr;
    QTabWidget *tabs_=nullptr;
    QLineEdit *title_=nullptr;
    QTextEdit *preview_=nullptr,*rich_=nullptr;
    QPlainTextEdit *code_=nullptr;
    QPushButton *save_=nullptr,*reload_=nullptr,*txt_=nullptr,*htmlExport_=nullptr;
    QList<QPushButton*> formatting_;
    QLabel *status_=nullptr,*rulate_=nullptr,*qcSummary_=nullptr,*findStatus_=nullptr,*alignment_=nullptr;
    QListWidget *issues_=nullptr,*global_=nullptr;
    QCheckBox *latin_=nullptr,*cjk_=nullptr;
    QWidget *findPanel_=nullptr;
    QLineEdit *findText_=nullptr,*replaceText_=nullptr;
    QCheckBox *matchCase_=nullptr,*wholeWords_=nullptr;
    QPushButton *toggleFind_=nullptr,*findNext_=nullptr,*findPrev_=nullptr;
    QPushButton *replaceOne_=nullptr,*replaceAll_=nullptr;
    QPushButton *bookQc_=nullptr,*bookStop_=nullptr,*alice_=nullptr;
    QLabel *literalStatus_=nullptr,*bookSummary_=nullptr;
};
