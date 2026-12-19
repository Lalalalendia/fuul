#pragma once
#include <QDialog>
#include <QJsonArray>
#include <QJsonObject>
#include <QPointer>
#include <QString>

class QCloseEvent;
class QComboBox;
class QLabel;
class QPushButton;
class QTableWidget;

class ErolateWorkspace final : public QDialog {
public:
    ErolateWorkspace(const QString &program,const QString &root,qint64 owner,QWidget *parent);
    void reload(qint64 preferred=0);
    bool uncertain() const { return uncertain_; }
    void reject() override;
protected:
    void closeEvent(QCloseEvent *event) override;
private:
    QJsonObject call(const QJsonObject &request,bool write=false);
    bool mutate(const QJsonObject &request,const QString &expected);
    void render(const QJsonObject &snapshot,qint64 preferred);
    void controls();
    QJsonObject selectedBook() const;
    QJsonObject selectedProject() const;
    QJsonObject selectedMatch(qint64 project) const;
    qint64 link() const;
    void initialize();
    void addLink();
    void importCatalog();
    void syncCatalog();
    void exclude();
    void matchBook(bool remove);
    void autoMatch();
    void previewAds();
    void runAds(const QJsonObject &plan,const QJsonArray &projects,const QJsonObject &recovery);

    QString program_,root_;
    qint64 owner_;
    QComboBox *links_=nullptr;
    QTableWidget *books_=nullptr,*projects_=nullptr;
    QLabel *status_=nullptr,*receipts_=nullptr;
    QPushButton *initialize_=nullptr,*add_=nullptr,*refresh_=nullptr,*import_=nullptr,
        *exclude_=nullptr,*match_=nullptr,*unmatch_=nullptr,*auto_=nullptr,*sync_=nullptr,*ads_=nullptr;
    QJsonObject snapshot_;
    QPointer<QDialog> syncJob_;
    bool busy_=false,closing_=false,uncertain_=false;
};
