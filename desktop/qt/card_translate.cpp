#include "project_card.h"
#include "window.h"
#include "card_quality.h"
#include <QPushButton>

void ProjectCard::translateSelected() {
    auto *window=dynamic_cast<Window*>(parentWidget());
    if (!window || !translate_->isEnabled()) return;
    if (translationBackend_->currentIndex()==1) { translateAiStudio(*window); return; }
    if (window->liveBatchPilot()) { reviewBatchSelected(); return; }
    if (window->batchMode()) { translateBatchSelected(*window); return; }
    const auto rows=toc_->selectionModel()->selectedRows(0);
    if (rows.size()!=1 || rows.front().row()<0 || rows.front().row()>=chapterRows_.size()) return;
    const auto chapter=chapterRows_[rows.front().row()].toObject();
    const auto source=chapter["project_source_id"].toInteger();
    if (source<=0 || source!=selectedSource() || !window->translationAvailable(chapter,account_,project_)) return;
    if (!window->approveTranslation(chapter,account_,project_,this)) return;
    const auto finish=[self=QPointer<ProjectCard>(this),source](bool confirmed,bool cancelled) {
        if (!self) return;
        self->controlPending_=false;
        self->setEnabled(true);
        if (!confirmed || cancelled) {
            self->status_->setText(confirmed?"Перевод отменён, очередь сохранена":
                                   "HOLD: результат перевода не подтверждён");
            self->updateControls();
            return;
        }
        self->qualityPages_->invalidate();
        self->refreshSource_=source;
        self->loaded_=false;
        self->sourceLoaded_=false;
        self->updateControls();
        self->request();
    };
    controlPending_=true;
    updateControls();
    setEnabled(false);
    if (!window->startTranslation(chapter,account_,project_,finish)) finish(false,false);
}

void ProjectCard::translateAiStudio(Window &window) {
    const auto chapters=selectedBatchRows();
    if (!window.aiStudioAvailable() || !window.aiStudioSelection(chapters,selectedSource())) return;
    controlPending_=true;
    updateControls();
    const auto source=selectedSource();
    window.runAiStudio(account_,project_,source,chapters,this);
    controlPending_=false;
    qualityPages_->invalidate();
    refreshSource_=source;
    loaded_=false;
    sourceLoaded_=false;
    updateControls();
    request();
}
