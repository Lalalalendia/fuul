#pragma once
#include <QCheckBox>
#include <QDialog>
#include <QJsonArray>
#include <QJsonObject>
#include <QLabel>
#include <QMainWindow>
#include <QProcess>
#include <QPointer>
#include <QProgressBar>
#include <QPushButton>
#include <QStandardItemModel>
#include <QTableView>
#include <QTabWidget>
#include <QTimer>
#include <QHash>
#include <functional>
#include "translation_tasks.h"

class CollectionDialog;
class LinkedNetworkPage;
class QCloseEvent;
class QComboBox;
class QLineEdit;

class Window final : public QMainWindow {
public:
    Window(const QString &backend, const QString &database, bool fixtureMode = false,
           bool managedProfile = false, bool liveProfile = false);
    ~Window() override;
    void enableWorkspaceRegistry();
    bool workspaceRegistry() const { return workspaceRegistry_; }
    bool configureUpdateEntry(const QString &backend);
    bool configureOrdinaryUpdates(const QString &backend);
    bool configurePublicationLab(const QString &executor);
    bool publicationLabMode() const { return !publicationLab_.isEmpty(); }
    bool workspacePublicationMode() const { return !workspacePublication_.isEmpty(); }
    bool openWorkspacePublication(qint64 account,qint64 project,qint64 source,const QJsonArray &indexes,QWidget *parent);
    bool syncWorkspaceRulate(qint64 account,qint64 project,bool texts,QWidget *parent,bool openBook=false,bool discovery=false);
    void openWorkspaceKeys(QWidget *parent=nullptr);
    bool editWorkspaceAdSettings(qint64 account,qint64 project,QWidget *parent);
    bool maintainWorkspaceAds(qint64 account,qint64 project,const QJsonArray &ids,QWidget *parent);
    bool reuploadWorkspaceRulate(qint64 account,qint64 project,const QJsonArray &ids,bool file,QWidget *parent);
    bool openPublicationLab(qint64 account,qint64 project,qint64 source,const QJsonArray &indexes,QWidget *parent);
    bool configureCollection(const QString &collector, const QString &worker, const QString &origin);
    bool collectionAvailable(const QJsonObject &source) const;
    bool publicCollectionAvailable(const QJsonObject &source) const;
    bool publicRecollectAvailable(const QJsonObject &source) const;
    QJsonObject previewPublicChapter(const QJsonObject &source,qint64 account,qint64 project,
        qint64 chapter,const QString &revision,const QString &url,QWidget *parent);
    bool syncPublicSourceToc(const QJsonObject &source,qint64 account,qint64 project,QWidget *parent);
    bool startPublicCollection(const QJsonObject &source,qint64 account,qint64 project,
                               std::function<void(bool,bool)> done);
    bool configureTranslation(const QString &executor,bool live=false);
    bool aiStudioAvailable() const;
    bool aiStudioSelection(const QJsonArray &chapters,qint64 source) const;
    void runAiStudio(qint64 account,qint64 project,qint64 source,const QJsonArray &chapters,QWidget *parent);
    bool configureBatch(const QString &executor,bool live=false);
    bool liveBatchPilot() const { return liveBatchPilot_; }
    TaskSnapshot translationTask(qint64 account,qint64 project) const;
    QJsonObject generateGlossary(qint64 account,qint64 project,qint64 source,const QJsonArray &chapters,QWidget *parent,
                                 const QJsonArray &initial={});
    bool batchRecoveryAvailable(qint64 account,qint64 project,qint64 source) const;
    bool recoverBatch(qint64 account,qint64 project,qint64 source,QWidget *parent,
                      const QString &expectedSha={});
    bool batchMode() const { return !batchExecutor_.isEmpty(); }
    bool aliceSelectionAvailable() const;
    QJsonObject reviewAliceSelection(qint64 account,qint64 project,qint64 source,qint64 chapter,
        const QString &revision,const QString &selection,QWidget *parent);
    bool batchReviewAvailable(const QJsonArray &chapters,qint64 account,qint64 project,qint64 source) const;
    bool reviewBatchKeys(const QJsonArray &chapters,qint64 account,qint64 project,qint64 source,QWidget *parent);
    bool batchAvailable(const QJsonArray &chapters,qint64 account,qint64 project,qint64 source) const;
    bool startBatch(const QJsonArray &chapters,qint64 account,qint64 project,qint64 source,
                    std::function<void(bool,bool)> done);
    bool translationAvailable(const QJsonObject &chapter,qint64 account,qint64 project) const;
    bool approveTranslation(const QJsonObject &chapter,qint64 account,qint64 project,QWidget *parent);
    bool liveTranslationPilot() const { return !livePlan_.isEmpty(); }
    bool startTranslation(const QJsonObject &chapter,qint64 account,qint64 project,
                          std::function<void(bool,bool)> done);
    bool collectionIdle() const {
        return !collectionActive_ && !collectionUncertain_ && !draining_ && !pinPending_ && !sourceEditDone_ && registryOperation_.isEmpty();
    }
    bool managedProfile() const { return managedProfile_; }
    bool startCollection(const QJsonObject &source, qint64 account, qint64 project,
                         const QList<qint64> &indexes, std::function<void(bool,bool)> done);
    bool shutdownReaderForHealth();
    void restrictSupervisedSession();
    bool loaded() const { return ready_ && !busy_ && !failed_; }
    bool failed() const { return failed_; }
    bool fixtureWritable() const { return fixtureWritable_ && collectionIdle(); }
    bool saveProjectControl(QJsonObject request, std::function<void(bool)> done);
    bool saveSourceCopy(qint64 account, qint64 project, qint64 source, qint64 chapter,
                        const QString &revision, const QString &text, std::function<void(bool)> done);
    bool saveTranslation(qint64 account, qint64 project, qint64 source, qint64 chapter,
                         const QString &revision, const QString &html, std::function<void(bool)> done);

protected:
    void closeEvent(QCloseEvent *event) override;

private:
    TaskObserver translationTaskObserver(qint64 account,qint64 project,qint64 source);
    TaskSnapshot retainedTranslationTask(qint64 account,qint64 project) const;
    bool startApprovedBatch(const QByteArray &approved,qint64 account,qint64 project,qint64 source);
    bool startOwnedJob(const QString &program,const QStringList &args,int total,qint64 chapter,
                       std::function<void(bool,bool)> done,const QByteArray &initialInput={},
                       TaskObserver observer={});
    bool submitFixtureWrite(QJsonObject request, std::function<void(bool)> done);
    bool saveChapterEdit(const QString &operation, qint64 account, qint64 project, qint64 source,
                         qint64 chapter, const QString &revision, const QString &text, std::function<void(bool)> done);
    void build();
    QWidget *buildAccounts();
    QWidget *buildBookCatalog();
    QWidget *buildLinkedNetwork();
    void updateLinkedNetworkActions();
    QJsonObject linkedNetworkRequest(const QJsonObject &request);
    void updateBookCatalogActions();
    void refreshBookCatalog();
    void showCatalogDetails();
    void openCatalogProject();
    void exportBookCatalog();
    void changeCatalogStage();
    void bindCatalogOriginal();
    void attachCatalogToc();
    void changeCatalogAccount();
    QJsonObject catalogRequest(const QJsonObject &request);
    QJsonArray catalogSelection() const;
    QWidget *buildProjects();
    QPushButton *button(const QString &id, const QString &label, QLayout *layout);
    void connectView();
    void send(QJsonObject message);
    void receive();
    void reply(const QJsonObject &message);
    void failure();
    void choose();
    void setFilters();
    void sortProjects(int column, Qt::SortOrder order);
    void projectMenu(const QPoint &point);
    void pinProject(qint64 account, qint64 id, bool pinned, int generation);
    void selectIds();
    void setAccounts(const QJsonObject &value);
    void setProjects(const QJsonObject &value);
    void updateCounters();
    void continueManagedDrain();
    void updateRegistryActions();
    void deleteSelectedProjects();
    void bulkWorkspaceAds();
    void openAccountStatistics();
    void exportAccountMetadata();
    QJsonObject accountReport(qint64 account,const QString &kind,const QString &path={});
    void bulkRulate(bool texts,bool discovery,bool allVisible,bool allAccount=false);
    void importRulateAccountBooks(bool full=false);
    void configureWorkspaceTranslation();
    void configureWorkspacePublication();
    void openWorkspaceBoosty();
    void openWorkspaceErolate();
    bool autoBatchRecoveryOnly() const;
    void recoverQueuedBatch(const QStringList &scope,const QJsonObject &request);
    void openWorkspaceAutomation();
    void openWorkspaceAutomationLog();
    void configureSourceMonitor();
    void openSourceMonitorSettings();
    void startSourceMonitorTick();
    void receiveSourceMonitor();
    void finishSourceMonitor(bool clean);
    void updateSourceMonitorAction();
    QString sourceMonitorSettingsPath() const;
    QJsonObject requestWorkspaceKeys(QJsonObject request);
    void registerAccount();
    void openWorkspaceAdSettings();
    void authorizeRulate();
    void registerProject();
    void submitRegistry(QJsonObject request);
    bool registryReply(const QJsonObject &message);

    QTabWidget *tabs_ = nullptr;
    LinkedNetworkPage *linkedNetwork_ = nullptr;
    QTableView *catalogTable_ = nullptr;
    QLabel *catalogStatus_ = nullptr;
    QLineEdit *catalogSearch_ = nullptr;
    QComboBox *catalogStage_ = nullptr;
    QPushButton *catalogRefresh_ = nullptr, *catalogExternal_ = nullptr, *catalogClear_ = nullptr;
    QPushButton *catalogDetails_ = nullptr, *catalogOpen_ = nullptr, *catalogExport_ = nullptr;
    QPushButton *catalogChangeStage_ = nullptr, *catalogBind_ = nullptr, *catalogToc_ = nullptr;
    QPushButton *catalogAccount_ = nullptr;
    QString catalogExternalPath_;
    bool catalogAttempted_ = false, catalogLoaded_ = false;
    QTableView *accounts_ = nullptr;
    QTableView *projects_ = nullptr;
    QStandardItemModel *accountModel_ = nullptr;
    QStandardItemModel *projectModel_ = nullptr;
    QLabel *context_ = nullptr;
    QLabel *status_ = nullptr;
    QCheckBox *active_ = nullptr;
    QCheckBox *completed_ = nullptr;
    QCheckBox *archive_ = nullptr;
    QProgressBar *progress_ = nullptr;
    QHash<QString, QPushButton*> buttons_;
    QProcess backend_;
    QTimer poll_;
    QTimer monitorTimer_;
    QProcess monitorWorker_;
    QByteArray monitorBuffer_;
    QJsonObject monitorTerminal_;
    qint64 monitorCursor_ = 0;
    int monitorHours_ = 6, monitorPhase_ = 0;
    bool monitorEnabled_ = false, monitorPaused_ = false, monitorFault_ = false;
    int epoch_ = 0;
    bool busy_ = false;
    bool pollPending_ = false;
    bool ready_ = false;
    bool failed_ = false;
    bool fixtureMode_ = false;
    bool managedProfile_ = false, draining_ = false, drainScheduled_ = false, readerClosing_ = false;
    bool fixtureWritable_ = false, pinPending_ = false;
    bool workspaceRegistry_ = false;
    QString registryOperation_;
    QJsonObject workspaceKeysReply_;
    qint64 registryAccount_ = -1;
    QString collector_, collectionWorker_, collectionOrigin_, translator_;
    qint64 replayChapter_ = 0;
    QJsonObject livePlan_;
    QString liveReviewHash_;
    QByteArray liveDraft_;
    bool liveApproved_ = false;
    QString batchExecutor_, batchHash_, publicationLab_, workspacePublication_;
    QJsonObject batchManifest_;
    QHash<QString,TaskSnapshot> translationTasks_;
    bool liveBatchPilot_ = false;
    QPointer<QDialog> collectionJob_;
    bool collectionActive_ = false, collectionUncertain_ = false;
    bool autoBatchRecoveryOnly_ = false;
    std::function<void(bool)> sourceEditDone_;
    QJsonObject sourceEditRequest_;
};

int runReferenceTest(Window &window, const QString &output);

int runIntegratedUpdateTest(Window &window, const QString &output);

bool validateUpdateBootProbe(const QString &database, const QString &receipt, const QString &nonce);
int runUpdateBootProbe(Window &window, const QString &database, const QString &receipt, const QString &nonce, bool live = false, const QString &offer = {});

int runCollectionTest(Window &window, const QString &output);

int runPublicationTest(Window &window, const QString &output);

int runTranslationTest(Window &window, const QString &output);

int runBatchTest(Window &window,const QString &output,bool recoveryTest=false);
