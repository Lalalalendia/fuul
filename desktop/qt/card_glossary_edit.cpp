#include "card_glossary.h"
#include "window.h"
#include <QJsonDocument>
#include <QMessageBox>
#include <QPointer>
#include <QSet>
#include <QSignalBlocker>
#include <QTimer>
#include <algorithm>

namespace {
const QStringList fields{"original","rus","note"};

QJsonObject visibleFields(const QJsonObject &row) {
    QJsonObject result;
    for (const auto &field:fields) result[field]=row[field];
    return result;
}
}

bool GlossaryPage::writable() const {
    return host_ && host_->fixtureWritable() && ready_ && !saving_ && !awaiting_ &&
        !conflict_ && revision_.size()==64;
}

void GlossaryPage::updateEditing() {
    const QSignalBlocker block(table_);
    const bool edit=writable();
    table_->setEditTriggers(edit ? QAbstractItemView::EditTriggers(QAbstractItemView::DoubleClicked|QAbstractItemView::EditKeyPressed) :
                                  QAbstractItemView::EditTriggers(QAbstractItemView::NoEditTriggers));
    for (int row=0;row<table_->rowCount();++row)
        for (int col=0;col<table_->columnCount();++col) {
            auto *item=table_->item(row,col);
            if (item) item->setFlags(edit ? item->flags()|Qt::ItemIsEditable : item->flags()&~Qt::ItemIsEditable);
        }
    add_->setEnabled(edit);
    remove_->setEnabled(edit && !table_->selectionModel()->selectedRows(0).isEmpty());
    save_->setEnabled(edit && dirty_);
    reloadButton_->setEnabled(!saving_&&!awaiting_);
    const bool exchange=host_ && host_->workspaceRegistry();
    import_->setEnabled(exchange && edit && !dirty_);
    generate_->setEnabled(exchange && edit && !dirty_ && host_->batchMode() && bool(generateAction_));
    generate_->setToolTip("Выбор сохранённых глав, извлечение и канонизация Gemini; сохранить новые термины после проверки");
    export_->setEnabled(exchange && ready_ && !dirty_ && !saving_ && !awaiting_ && !conflict_ && revision_.size()==64);
    import_->setToolTip("Импорт терминов JSON/TXT с предпросмотром; затем сохраните изменения");
    export_->setToolTip("Экспорт сохранённых терминов, не резервная копия истории");
    int terms=0;
    for (const auto &row:rows_) terms+=!row.toObject()["original"].toString().trimmed().isEmpty();
    status_->setText(QString("Глоссарий проекта: %1 терминов").arg(terms));
    QString info;
    if (saving_) info="Сохранение…";
    else if (awaiting_) info="Перечитывание сохранённых данных…";
    else if (conflict_) info="Данные изменились · перечитайте глоссарий";
    else if (dirty_) info="Есть несохранённые изменения";
    else if (!edit && !snapshotWarning_.isEmpty()) info="Проверьте зеркала · только чтение";
    else if (!edit) info="Только чтение";
    else if (!snapshotWarning_.isEmpty()) info="История JSON отличается от SQL-проекции";
    warning_->setText(info);
    warning_->setToolTip(snapshotWarning_);
}

void GlossaryPage::onCellChanged(QTableWidgetItem *item) {
    if (!item || !writable()) return;
    const auto index=item->data(Qt::UserRole).toInt();
    const auto col=item->column();
    if (index<0 || index>=rows_.size() || col<0 || col>=fields.size()) return;
    auto row=rows_[index].toObject();
    const auto text=item->text();
    if (row[fields[col]].toString()==text) return;
    row[fields[col]]=text;
    auto keys=row["sort_keys"].toArray();
    while (keys.size()<3) keys.append("");
    keys[col]=text.trimmed().toCaseFolded();
    row["sort_keys"]=keys;
    rows_[index]=row;
    dirty_=true;
    updateEditing();
    // Refresh a filtered view only after the current editor has committed.
    // Preserve row identities in rows_; the existing revision-bound patch
    // remains independent of search and page ordering.
    if (!search_->text().trimmed().isEmpty() || filter_->currentIndex()!=0)
        QTimer::singleShot(0,this,[this]{if (!saving_ && !awaiting_) render();});
}

void GlossaryPage::addRow() {
    if (!writable()) return;
    clearFilters();
    const int index=rows_.size();
    rows_.append(QJsonObject{{"original",""},{"rus",""},{"note",""},
                              {"sort_keys",QJsonArray{"","",""}}});
    dirty_=true;
    page_=static_cast<int>(rows_.size()); // render clamps after rebuilding the full order
    render();
    for (int row=0;row<table_->rowCount();++row) {
        auto *item=table_->item(row,0);
        if (item->data(Qt::UserRole).toInt()!=index) continue;
        table_->setCurrentCell(row,0);
        table_->editItem(item);
        break;
    }
}

void GlossaryPage::removeRows() {
    if (!writable()) return;
    QSet<int> indexes;
    for (const auto &index:table_->selectionModel()->selectedRows(0))
        indexes.insert(table_->item(index.row(),0)->data(Qt::UserRole).toInt());
    if (indexes.isEmpty()) return;
    auto ordered=indexes.values();
    std::sort(ordered.begin(),ordered.end(),std::greater<int>());
    for (int index:ordered) if (index>=0 && index<rows_.size()) rows_.removeAt(index);
    dirty_=true;
    page_=qMin(page_,totalPages()-1);
    render();
}

QJsonArray GlossaryPage::changes() const {
    QSet<int> retained;
    QJsonArray changes;
    for (const auto &entry:rows_) {
        const auto row=entry.toObject();
        const auto fields=visibleFields(row);
        const auto index=row["_index"].toInt(-1);
        if (index<0) changes.append(QJsonObject{{"row",fields}});
        else if (index<baseline_.size()) {
            retained.insert(index);
            if (fields!=visibleFields(baseline_[index].toObject()))
                changes.append(QJsonObject{{"index",index},{"row",fields}});
        }
    }
    for (int i=0;i<baseline_.size();++i)
        if (!retained.contains(i)) changes.append(QJsonObject{{"index",i},{"row",QJsonValue(QJsonValue::Null)}});
    return changes;
}

void GlossaryPage::save() {
    if (!writable() || !dirty_) return;
    for (const auto &row:rows_) {
        if (row.toObject()["original"].toString().trimmed().isEmpty()) {
            QMessageBox::information(this,"Глоссарий","Заполните оригинал термина или удалите пустую строку.");
            return;
        }
    }
    const auto patch=changes();
    if (patch.isEmpty()) {dirty_=false;updateEditing();return;}
    QJsonObject request{{"op","glossary_edit"},{"account",account_},{"id",project_},{"source",0},
                        {"revision",revision_},{"changes",patch}};
    if (patch.size()>4096 || QJsonDocument(request).toJson(QJsonDocument::Compact).size()>260000) {
        QMessageBox::warning(this,"Глоссарий","Пакет изменений слишком велик; сохраните меньшую партию.");
        return;
    }
    saving_=true;
    updateEditing();
    if (!host_->saveProjectControl(request,[self=QPointer<GlossaryPage>(this)](bool saved){
        if (self) self->finishSave(saved);
    })) finishSave(false);
}

void GlossaryPage::finishSave(bool saved) {
    saving_=false;
    if (!saved) {
        updateEditing();
        warning_->setText("Сохранение не подтверждено · правки оставлены");
        return;
    }
    dirty_=false;
    awaiting_=true;
    updateEditing();
    reload_();
}

bool GlossaryPage::discard() {
    if (saving_||awaiting_) return false;
    if (!dirty_) return true;
    return QMessageBox::question(this,"Несохранённые изменения",
        "Отменить несохранённые изменения глоссария?",QMessageBox::Discard|QMessageBox::Cancel,
        QMessageBox::Cancel)==QMessageBox::Discard;
}

bool GlossaryPage::canClose() {
    return discard();
}

void GlossaryPage::reload() {
    if (!discard()) return;
    dirty_=false;
    awaiting_=true;
    updateEditing();
    reload_();
}

void GlossaryPage::unavailable() {
    ready_=false;
    awaiting_=false;
    updateEditing();
    warning_->setText("Не удалось перечитать глоссарий");
}
