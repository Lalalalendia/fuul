#pragma once
#include <QDialog>
#include <QJsonArray>
#include <QJsonObject>
#include <QTimer>

class OwnedReadProcess;
class QCheckBox;
class QComboBox;
class QDoubleSpinBox;
class QLabel;
class QPlainTextEdit;
class QPushButton;

// Local read-only preview. There is intentionally no submit control.
class PublicationDialog final : public QDialog {
public:
    PublicationDialog(const QString &backend,const QString &database,qint64 account,
                      qint64 project,qint64 source,const QJsonArray &indexes,QWidget *parent);
    ~PublicationDialog() override;

private:
    void invalidate();
    void request();
    void complete();
    void fail();
    void setOptionsEnabled(bool enabled);
    bool validSummary(const QJsonObject &review) const;
    void render(const QJsonObject &review);
    const QString backend_,database_;
    const qint64 account_,project_,source_;
    const QJsonArray indexes_;
    QJsonObject requested_;
    OwnedReadProcess *process_ = nullptr;
    QTimer timeout_;
    QByteArray bytes_;
    QLabel *status_ = nullptr;
    QPlainTextEdit *summary_ = nullptr;
    QCheckBox *paid_ = nullptr,*delayed_ = nullptr,*gaps_ = nullptr;
    QComboBox *timing_ = nullptr;
    QDoubleSpinBox *seconds_ = nullptr;
    QPushButton *preview_ = nullptr;
};
