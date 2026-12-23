#pragma once
#include <QObject>
#include <QAbstractTableModel>
#include <QStringList>
#include <QJsonArray>
#include <QJsonObject>
#include <QHash>
#include <functional>
#include <QCheckBox>
#include <QLabel>
#include <QLineEdit>
#include "owned_read_process.h"
#include <QPushButton>
#include <QTabWidget>
#include <QTimer>
#include <QTableView>
#include <QComboBox>
#include <QProgressBar>
#include <QStringListModel>
#include "translation_tasks.h"

class MetricsTable;
class BookmarkChart;

// One independent query-only subprocess, lazy on first visit. Source switching
// and glossary viewing do not cancel or alter the statistics request.
class CardMetrics final : public QObject {
public:
    CardMetrics(QTabWidget *tabs, const QString &backend, const QString &database,
                qint64 account, qint64 project, QObject *parent);
    void setTasks(const TaskSnapshot &snapshot);
    void configureAdvertising(std::function<bool(qint64)> edit,std::function<void()> maintain);
    void setAdvertisingAccess(bool local,bool remote);
    void refreshAdvertising();

private:
    QWidget *buildAds();
    QWidget *buildStatistics();
    QWidget *buildTasks();
    void load();
    void receive(int exitCode, QProcess::ExitStatus exitStatus);
    void failure();
    void showAds(const QJsonObject &value);
    void showStatistics(const QJsonObject &value);
    void setLoading(bool loading);
    void renderTasks();
    void renderAdvertisingAccess();

    const QString backend_, database_;
    const qint64 account_, project_;
    OwnedReadProcess *process_ = nullptr;
    QTimer *timeout_ = nullptr;
    bool pending_ = false, loaded_ = false;
    QLineEdit *adTitle_ = nullptr;
    QCheckBox *newBook_ = nullptr, *newExcluded_ = nullptr;
    QLabel *mode_ = nullptr, *pool_ = nullptr, *mapping_ = nullptr, *usage_ = nullptr, *adStatus_ = nullptr;
    QPushButton *adBook_ = nullptr, *adPool_ = nullptr, *adMaintain_ = nullptr, *adRefresh_ = nullptr;
    QPushButton *refresh_ = nullptr;
    bool adFresh_=false, adLocal_=false, adRemote_=false, adActing_=false;
    std::function<bool(qint64)> editAds_;
    std::function<void()> maintainAds_;
    MetricsTable *adRows_ = nullptr, *dailyRows_ = nullptr, *bookmarkRows_ = nullptr;
    BookmarkChart *chart_ = nullptr;
    QLabel *scope_ = nullptr, *statsStatus_ = nullptr;
    QHash<QString, QLabel*> values_;
    QProgressBar *adProgress_=nullptr,*taskProgress_=nullptr;
    QComboBox *taskFilter_=nullptr;
    QStringListModel *taskRows_=nullptr;
    QLabel *taskStatus_=nullptr,*taskExecutor_=nullptr,*taskNetwork_=nullptr;
    TaskSnapshot taskSnapshot_;
};

class MetricsTable final : public QAbstractTableModel {
public:
    MetricsTable(QStringList headers, QStringList keys, QObject *parent = nullptr,
                 bool newestFirst = false);
    int rowCount(const QModelIndex &parent = {}) const override;
    int columnCount(const QModelIndex &parent = {}) const override;
    QVariant headerData(int section, Qt::Orientation orientation, int role) const override;
    QVariant data(const QModelIndex &index, int role) const override;
    void setRows(QJsonArray rows);
private:
    const QStringList headers_, keys_;
    const bool newestFirst_;
    QJsonArray rows_;
};

class BookmarkChart final : public QWidget {
public:
    explicit BookmarkChart(QWidget *parent = nullptr);
    void setPoints(const QJsonArray &points);
protected:
    void paintEvent(QPaintEvent *event) override;
private:
    QJsonArray points_;
};
