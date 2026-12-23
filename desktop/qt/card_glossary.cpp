#include "card_glossary.h"
#include <QSignalBlocker>
#include <utility>
#include <QHeaderView>
#include <QHBoxLayout>
#include <QVBoxLayout>
#include <algorithm>
#include <QHash>

namespace {
constexpr int pageSize = 100;
QPushButton *button(QHBoxLayout *layout, const QString &title, const QString &id = {}) {
    auto *b = new QPushButton(title);
    if (!id.isEmpty()) b->setObjectName(id);
    layout->addWidget(b);
    return b;
}
}

GlossaryPage::GlossaryPage(Window *host,qint64 account,qint64 project,std::function<void()> reload)
    : host_(host),account_(account),project_(project),reload_(std::move(reload)) {
    auto *root = new QVBoxLayout(this);
    root->setContentsMargins(4,4,4,4);
    root->setSpacing(6);
    auto *status = new QHBoxLayout;
    status_ = new QLabel("Глоссарий проекта: не загружен");
    warning_ = new QLabel;
    warning_->setObjectName("card_glossary_warning");
    warning_->setTextFormat(Qt::PlainText);
    warning_->setStyleSheet("font-weight:bold; color:#b27600;");
    status->addWidget(status_);
    status->addStretch();
    status->addWidget(warning_);
    root->addLayout(status);
    auto *filters=new QHBoxLayout;
    search_=new QLineEdit;
    search_->setObjectName("glossary_search");
    search_->setPlaceholderText("Поиск по оригиналу, переводу и контексту");
    search_->setClearButtonEnabled(true);
    search_->setMaxLength(4096);
    filters->addWidget(search_,1);
    filter_=new QComboBox;
    filter_->setObjectName("glossary_filter");
    filter_->addItems({"Все термины","Без перевода","Повтор оригинала","Без оригинала"});
    filters->addWidget(filter_);
    auto *clear=button(filters,"Сбросить","glossary_clear_filters");
    root->addLayout(filters);
    table_ = new QTableWidget(0,3);
    table_->setObjectName("card_glossary_table");
    table_->setHorizontalHeaderLabels({"Оригинал", "Перевод", "Примечание (Контекст)"});
    table_->verticalHeader()->setDefaultSectionSize(30);
    table_->setWordWrap(true);
    table_->setSelectionBehavior(QAbstractItemView::SelectRows);
    table_->setSelectionMode(QAbstractItemView::ExtendedSelection);
    table_->setEditTriggers(QAbstractItemView::NoEditTriggers);
    auto *header = table_->horizontalHeader();
    for (int i=0; i<3; ++i) header->setSectionResizeMode(i, QHeaderView::Stretch);
    header->setSectionsClickable(true);
    header->setSortIndicatorShown(true);
    header->setSortIndicator(column_, direction_);
    connect(header, &QHeaderView::sectionClicked, this, [this](int col) {
        if (col < 0 || col >= 3) return;
        direction_ = col == column_ && direction_ == Qt::AscendingOrder ? Qt::DescendingOrder : Qt::AscendingOrder;
        column_ = col;
        page_ = 0;
        table_->horizontalHeader()->setSortIndicator(column_, direction_);
        render();
    });
    root->addWidget(table_,1);
    auto *pagination = new QHBoxLayout;
    pagination->addStretch();
    first_ = button(pagination,"<< В начало","glossary_first");
    prev_ = button(pagination,"< Назад","glossary_prev");
    pageInfo_ = new QLabel("Страница 1 / 1 (Всего: 0)");
    pageInfo_->setObjectName("glossary_page_info");
    pageInfo_->setAlignment(Qt::AlignCenter);
    pagination->addWidget(pageInfo_);
    next_ = button(pagination,"Вперед >","glossary_next");
    last_ = button(pagination,"В конец >>","glossary_last");
    pagination->addStretch();
    root->addLayout(pagination);
    connect(first_, &QPushButton::clicked, this, [this] { changePage(0); });
    connect(prev_, &QPushButton::clicked, this, [this] { changePage(page_-1); });
    connect(next_, &QPushButton::clicked, this, [this] { changePage(page_+1); });
    connect(last_, &QPushButton::clicked, this, [this] { changePage(totalPages()-1); });
    auto *actions = new QHBoxLayout;
    add_ = button(actions,"➕ Добавить","glossary_add");
    remove_ = button(actions,"➖ Удалить","glossary_remove");
    save_ = button(actions,"💾 Сохранить в проект","glossary_save");
    reloadButton_ = button(actions,"↻ Перечитать","glossary_reload");
    connect(add_,&QPushButton::clicked,this,&GlossaryPage::addRow);
    connect(remove_,&QPushButton::clicked,this,&GlossaryPage::removeRows);
    connect(save_,&QPushButton::clicked,this,&GlossaryPage::save);
    connect(reloadButton_,&QPushButton::clicked,this,&GlossaryPage::reload);
    connect(table_,&QTableWidget::itemChanged,this,&GlossaryPage::onCellChanged);
    connect(table_,&QTableWidget::itemSelectionChanged,this,&GlossaryPage::updateEditing);
    actions->addStretch();
    import_ = button(actions,"Импорт…","glossary_import");
    export_ = button(actions,"Экспорт…","glossary_export");
    connect(import_,&QPushButton::clicked,this,&GlossaryPage::importTerms);
    connect(export_,&QPushButton::clicked,this,&GlossaryPage::exportTerms);
    generate_ = button(actions,"✨ Генерация AI…","glossary_generate");
    connect(generate_,&QPushButton::clicked,this,[this] {
        if (writable() && !dirty_ && generateAction_) generateAction_();
    });
    root->addLayout(actions);
    generate_->setText("Пополнить по главам…");
    auto *generationHint=new QLabel("Выбор глав и остановка генерации — в окне задания. Существующие термины не заменяются.");
    generationHint->setWordWrap(true);
    root->addWidget(generationHint);
    connect(search_,&QLineEdit::textChanged,this,[this]{page_=0;render();});
    connect(filter_,qOverload<int>(&QComboBox::currentIndexChanged),this,[this]{page_=0;render();});
    connect(clear,&QPushButton::clicked,this,[this]{clearFilters();page_=0;render();});
    render();
}

void GlossaryPage::setSnapshot(const QJsonObject &value) {
    const auto revision = value["edit_revision"].toString();
    if (dirty_ && !awaiting_) {
        if (revision != revision_) conflict_ = true;
        updateEditing();
        return;
    }
    revision_ = revision;
    snapshotWarning_ = value["warning"].toString();
    baseline_ = value["rows"].toArray();
    rows_ = {};
    for (int i=0;i<baseline_.size();++i) {
        auto row = baseline_[i].toObject();
        row["_index"] = i;
        rows_.append(row);
    }
    ready_ = value["rows"].isArray();
    dirty_ = saving_ = awaiting_ = conflict_ = false;
    status_->setToolTip(value["origin"].toString()=="json"?"JSON":"SQLite");
    render();
}

void GlossaryPage::clearFilters() {
    const QSignalBlocker searchBlock(search_),filterBlock(filter_);
    search_->clear();
    filter_->setCurrentIndex(0);
}

QList<int> GlossaryPage::filteredRows() const {
    const auto query=search_->text().trimmed().toCaseFolded();
    const auto filter=filter_->currentIndex();
    QHash<QString,int> originals;
    if (filter==2)
        for (const auto &entry:rows_) {
            const auto key=entry.toObject()["original"].toString().trimmed().toCaseFolded();
            if (!key.isEmpty()) ++originals[key];
        }
    QList<int> result;
    result.reserve(rows_.size());
    for (int i=0;i<rows_.size();++i) {
        const auto row=rows_[i].toObject();
        const auto original=row["original"].toString().trimmed().toCaseFolded();
        const auto translation=row["rus"].toString().trimmed().toCaseFolded();
        if ((filter==1 && !translation.isEmpty()) ||
            (filter==2 && (original.isEmpty() || originals.value(original)<2)) ||
            (filter==3 && !original.isEmpty())) continue;
        if (!query.isEmpty() && !original.contains(query) && !translation.contains(query) &&
            !row["note"].toString().toCaseFolded().contains(query)) continue;
        result.append(i);
    }
    return result;
}

int GlossaryPage::totalPages() const {
    return qMax(1, (int(order_.size()) + pageSize - 1) / pageSize);
}

void GlossaryPage::changePage(int page) {
    page_ = qBound(0, page, totalPages()-1);
    render();
}

void GlossaryPage::render() {
    const QSignalBlocker block(table_);
    // Rust supplies Python-compatible Unicode casefold/trim keys. Sort over the
    // full list, not the current 100-row page; keep empty cells last in both orders.
    order_=filteredRows();
    page_=qBound(0,page_,totalPages()-1);
    QList<QByteArray> keys;
    keys.reserve(rows_.size());
    for (const auto &row : rows_)
        keys.append(row.toObject()["sort_keys"].toArray().at(column_).toString().toUtf8());
    std::sort(order_.begin(), order_.end(), [&](int a, int b) {
        if (keys[a].isEmpty() != keys[b].isEmpty()) return !keys[a].isEmpty();
        if (keys[a].isEmpty()) return a < b;
        const int cmp = keys[a].compare(keys[b]);
        if (cmp == 0) return direction_ == Qt::AscendingOrder ? a < b : a > b;
        return direction_ == Qt::AscendingOrder ? cmp < 0 : cmp > 0;
    });
    table_->setRowCount(0);
    const QStringList fields{"original","rus","note"};
    for (int i=page_*pageSize; i<qMin((page_+1)*pageSize, int(order_.size())); ++i) {
        const auto row = rows_[order_[i]].toObject();
        const int visible = table_->rowCount();
        table_->insertRow(visible);
        for (int col=0; col<3; ++col) {
            auto *item = new QTableWidgetItem(row[fields[col]].toString());
            item->setData(Qt::UserRole,order_[i]);
            if (!writable()) item->setFlags(item->flags() & ~Qt::ItemIsEditable);
            table_->setItem(visible,col,item);
        }
    }
    pageInfo_->setText(QString("Страница %1 / %2 (Всего: %3)%4").arg(page_+1).arg(totalPages()).arg(rows_.size())
        .arg(order_.size()==rows_.size()?QString():QString(" · найдено: %1").arg(order_.size())));
    first_->setEnabled(page_>0);
    prev_->setEnabled(page_>0);
    next_->setEnabled(page_+1<totalPages());
    last_->setEnabled(page_+1<totalPages());
    updateEditing();
}

void GlossaryPage::setGenerationAction(std::function<void()> action) {
    generateAction_=std::move(action);
    updateEditing();
}
