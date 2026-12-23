#pragma once
#include <QWidget>
#include <QJsonObject>
#include <QJsonArray>
#include <QLabel>
#include <QPushButton>
#include <QTableWidget>
#include <QComboBox>
#include <QLineEdit>
#include <functional>

class Window;

class GlossaryPage final : public QWidget {
public:
    GlossaryPage(Window *host,qint64 account,qint64 project,std::function<void()> reload);
    void setSnapshot(const QJsonObject &value);
    void unavailable();
    bool canClose();
    void setGenerationAction(std::function<void()> action);
    bool stageGenerated(const QJsonArray &terms);
private:
    void render();
    void clearFilters();
    QList<int> filteredRows() const;
    int totalPages() const;
    void changePage(int page);
    void updateEditing();
    void onCellChanged(QTableWidgetItem *item);
    void addRow();
    void removeRows();
    void save();
    void reload();
    void importTerms();
    void exportTerms();
    bool stageIncoming(const QJsonArray &incoming,bool merge);
    QJsonArray changes() const;
    bool writable() const;
    bool discard();
    void finishSave(bool saved);

    Window *const host_;
    const qint64 account_,project_;
    const std::function<void()> reload_;
    QJsonArray baseline_, rows_;
    QString revision_, snapshotWarning_;
    bool dirty_ = false, saving_ = false, awaiting_ = false, conflict_ = false, ready_ = false;
    QPushButton *add_ = nullptr, *remove_ = nullptr, *save_ = nullptr, *reloadButton_ = nullptr;
    QList<int> order_;
    int column_ = 0, page_ = 0;
    Qt::SortOrder direction_ = Qt::AscendingOrder;
    QLabel *status_ = nullptr, *warning_ = nullptr, *pageInfo_ = nullptr;
    QTableWidget *table_ = nullptr;
    QLineEdit *search_ = nullptr;
    QComboBox *filter_ = nullptr;
    QPushButton *first_ = nullptr, *prev_ = nullptr, *next_ = nullptr, *last_ = nullptr;
    QPushButton *import_ = nullptr, *export_ = nullptr, *generate_ = nullptr;
    std::function<void()> generateAction_;
};
