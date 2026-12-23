#pragma once
#include <QDialog>
#include <QJsonArray>
#include <QJsonObject>
#include <QPointer>
#include <QProcess>
#include <QLabel>
#include <QComboBox>
#include <QTableWidget>
#include <QTabWidget>
#include <QTimer>
#include "translation_tasks.h"

class Window;
class GlossaryPage;
class CardQuality;
class CardLog;
class CardMetrics;
class QShowEvent;
class QPushButton;

class ProjectCard final : public QDialog {
public:
    ProjectCard(const QString &backend, const QString &database, qint64 account,
                qint64 project, QWidget *parent);
    ~ProjectCard() override;
    bool loaded() const { return loaded_; }
    bool sourceLoaded() const { return sourceLoaded_; }
    bool failed() const { return failed_; }
    void presentTranslationTask(qint64 account,qint64 project,const TaskSnapshot &snapshot,bool record=true);
    void accept() override;
    void reject() override;

protected:
    void showEvent(QShowEvent *event) override;

private:
    void build();
    QWidget *buildOverview();
    QWidget *buildRulate();
    QWidget *buildSource();
    void fitScreen();
    void request(qint64 source = 0);
    void receive(QProcess *proc, quint64 generation, qint64 source);
    void fail();
    void loadProject(const QJsonObject &value);
    void chooseSource();
    void loadSource(const QJsonObject &value);
    void renderRulate(const QJsonArray &links);
    void updateSelection();
    void updateControls();
    void changeLifecycle(int index);
    bool monitorToggleAvailable(const QJsonObject &source) const;
    void updateMonitorControls();
    void changeSourceMonitor(QTableWidgetItem *item);
    void changeLinks(bool add);
    void collectText();
    void importFile();
    void addPublicSource();
    void deleteProject();
    void collectSourceToc();
    void discoverSource();
    void exchangeChapters(const QString &kind);
    void exportRulateBook();
    void generateGlossary();
    void translateSelected();
    void translateAiStudio(Window &window);
    void translateBatchSelected(Window &window);
    void reviewBatchSelected();
    void recoverBatchSelected();
    QJsonArray selectedBatchRows() const;
    void previewPublication();
    void syncRulate(bool texts);
    void reuploadSelected(bool file);
    void maintainAds();
    void submitControl(QJsonObject request, qint64 source);
    qint64 selectedSource() const;
    void openRulateChapter(int row, int column);
    void openSourceChapter(int row, int column);
    void openTranslation(int row, int column);
    void openQualityChapter(qint64 source,qint64 chapter);
    void completeQualityNavigation();

    const QString backend_, database_;
    const qint64 account_, project_;
    QPointer<QProcess> reader_;
    QTimer timeout_;
    quint64 generation_ = 0;
    bool loaded_ = false, sourceLoaded_ = false, failed_ = false;
    QJsonArray sourceRows_, rulateRows_, chapterRows_;
    qint64 refreshSource_ = 0;
    qint64 qualityOpenSource_=0,qualityOpenChapter_=0;
    QLabel *id_ = nullptr, *url_ = nullptr, *count_ = nullptr, *owner_ = nullptr;
    QLabel *sync_ = nullptr, *cover_ = nullptr, *status_ = nullptr, *quality_ = nullptr;
    QLabel *numbering_ = nullptr, *selection_ = nullptr;
    QComboBox *lifecycle_ = nullptr, *translationBackend_ = nullptr;
    QString lifecycleState_;
    bool controlPending_ = false;
    QPushButton *link_ = nullptr, *unlink_ = nullptr, *collect_ = nullptr, *preview_ = nullptr;
    QPushButton *translate_ = nullptr, *batchReview_ = nullptr, *batchRecovery_ = nullptr;
    QPushButton *importFile_ = nullptr, *addSource_ = nullptr, *loadTranslation_ = nullptr, *sourceToc_ = nullptr, *discoverSource_ = nullptr;
    QPushButton *deleteProject_ = nullptr;
    QPushButton *openRulate_ = nullptr, *manualText_ = nullptr, *apiKeys_ = nullptr, *publish_ = nullptr;
    QPushButton *exportSource_ = nullptr, *exportTranslation_ = nullptr, *reimport_ = nullptr;
    QPushButton *readyImport_ = nullptr;
    QPushButton *rulateToc_ = nullptr, *rulateTexts_ = nullptr;
    QPushButton *reuploadFile_ = nullptr, *reuploadLinked_ = nullptr;
    QPushButton *rulateAds_ = nullptr, *exportBook_ = nullptr;
    QTableWidget *sources_ = nullptr, *rulate_ = nullptr, *toc_ = nullptr;
    QTabWidget *tabs_ = nullptr, *workspace_ = nullptr;
    GlossaryPage *glossary_ = nullptr;
    CardQuality *qualityPages_ = nullptr;
    CardLog *cardLog_ = nullptr;
    CardMetrics *metrics_ = nullptr;
};

int runCardTest(Window &window, const QString &output, bool write = false, bool translationWrite = false, bool glossaryWrite = false);
int runGlossaryCardActions(ProjectCard *card,QTabWidget *tabs,const QString &output);
