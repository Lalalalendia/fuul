#include "project_card.h"
#include "window.h"
#include <QPushButton>
#include <QSignalBlocker>

namespace {
const QStringList states{"active","completed","archive"};

QJsonArray selectedIds(QTableWidget *table,const QJsonArray &rows,const QString &key) {
    QJsonArray ids;
    for (const auto &index:table->selectionModel()->selectedRows(0)) {
        const auto row=index.row();
        if (row<0 || row>=rows.size()) return {};
        const auto value=rows[row].toObject()[key];
        if (value.toInteger()<=0) return {};
        ids.append(value);
    }
    return ids;
}
}

qint64 ProjectCard::selectedSource() const {
    const auto row=sources_->currentRow();
    return row<0 || row>=sourceRows_.size()?0:sourceRows_[row].toObject()["id"].toInteger();
}

void ProjectCard::updateControls() {
    auto *window=dynamic_cast<Window*>(parentWidget());
    const bool writable=window && window->fixtureWritable() && loaded_ && !failed_ && !controlPending_;
    lifecycle_->setEnabled(writable && states.contains(lifecycleState_));
    const bool source=writable && sourceLoaded_ && selectedSource()>0;
    const bool remote=source && !rulate_->selectionModel()->selectedRows(0).isEmpty();
    link_->setEnabled(remote && !toc_->selectionModel()->selectedRows(0).isEmpty());
    unlink_->setEnabled(remote);
    lifecycle_->setToolTip(writable?"Локальное состояние проекта":"Только чтение");
    for (auto *button:{link_,unlink_})
        button->setToolTip(writable?"Ручная связь сохранённых глав; без действий на сайте":"Только чтение");
}

void ProjectCard::changeLifecycle(int index) {
    if (index<0 || index>=states.size() || states[index]==lifecycleState_) return;
    submitControl({{"op","project_lifecycle"},{"source",0},{"expected",lifecycleState_},
                   {"state",states[index]}},selectedSource());
}

void ProjectCard::changeLinks(bool add) {
    const auto source=selectedSource();
    if (!sourceLoaded_ || source<=0 || !(add?link_:unlink_)->isEnabled()) return;
    const auto remote=selectedIds(rulate_,rulateRows_,"rulate_chapter_id");
    const auto local=selectedIds(toc_,chapterRows_,"chapter_index");
    if (remote.isEmpty() || (add && local.isEmpty())) return;
    QJsonObject request{{"op",add?"chapter_link":"chapter_unlink"},{"source",source},
                        {"rulate_ids",remote}};
    if (add) request["source_indexes"]=local;
    submitControl(request,source);
}

void ProjectCard::submitControl(QJsonObject request,qint64 source) {
    auto *window=dynamic_cast<Window*>(parentWidget());
    if (!window || !loaded_ || failed_ || controlPending_) return;
    request["account"]=account_;
    request["id"]=project_;
    const auto finish=[self=QPointer<ProjectCard>(this),source](bool saved) {
        if (!self) return;
        self->controlPending_=false;
        self->setEnabled(true);
        if (!saved) {
            const QSignalBlocker block(self->lifecycle_);
            self->lifecycle_->setCurrentIndex(states.indexOf(self->lifecycleState_));
            self->status_->setText("Изменение не сохранено — проверьте состояние проекта");
            self->updateControls();
            return;
        }
        self->refreshSource_=source;
        self->loaded_=false;
        self->sourceLoaded_=false;
        self->updateControls();
        self->request();
    };
    controlPending_=true;
    updateControls();
    setEnabled(false);
    status_->setText("Сохранение…");
    if (!window->saveProjectControl(request,finish)) finish(false);
}
