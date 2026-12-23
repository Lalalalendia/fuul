#include "project_card.h"
#include "card_metrics.h"
#include "window.h"
#include "card_glossary.h"
#include <QMessageBox>
#include "publication_dialog.h"
#include <QPushButton>
#include <QInputDialog>
#include <QLineEdit>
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
    updateMonitorControls();
    const bool writable=window && window->fixtureWritable() && loaded_ && !failed_ && !controlPending_;
    lifecycle_->setEnabled(writable && states.contains(lifecycleState_));
    importFile_->setEnabled(writable && window->workspaceRegistry() && account_ > 0);
    deleteProject_->setEnabled(importFile_->isEnabled());
    deleteProject_->setToolTip("Удалить только локальный проект после проверенной резервной копии. Книга на Rulate останется.");
    addSource_->setEnabled(importFile_->isEnabled());
    addSource_->setToolTip("Привязать новый URL поддерживаемого оригинала без загрузки и перезаписи глав");
    apiKeys_->setEnabled(importFile_->isEnabled());
    apiKeys_->setToolTip("Открыть локальные настройки ключей Gemini");
    importFile_->setToolTip("TXT/EPUB: новый локальный источник с предпросмотром, без перезаписи глав");
    const bool source=writable && sourceLoaded_ && selectedSource()>0;
    const bool exchange=source && window->workspaceRegistry() && account_>0;
    for (auto *button:{exportSource_,exportTranslation_,reimport_,readyImport_}) {
        button->setEnabled(exchange);
        button->setToolTip("Совместимый ZIP/DOCX выбранного источника, без запросов к сайтам");
    }
    readyImport_->setToolTip("TXT/DOCX/EPUB: готовый перевод без Gemini, с проверкой конфликтов");
    loadTranslation_->setEnabled(exchange);
    loadTranslation_->setToolTip(readyImport_->toolTip());
    const bool remote=source && !rulate_->selectionModel()->selectedRows(0).isEmpty();
    link_->setEnabled(remote && !toc_->selectionModel()->selectedRows(0).isEmpty());
    unlink_->setEnabled(remote);
    const auto row=sources_->currentRow();
    const bool canCollect=window && loaded_ && sourceLoaded_ && !failed_ && !controlPending_
        && row>=0 && row<sourceRows_.size()
        && (window->collectionAvailable(sourceRows_[row].toObject())
            || window->publicCollectionAvailable(sourceRows_[row].toObject()));
    sourceToc_->setEnabled(window && writable && row>=0 && row<sourceRows_.size()
        && window->publicCollectionAvailable(sourceRows_[row].toObject()));
    sourceToc_->setToolTip("Сверить и сохранить только оглавление поддерживаемого сайта; без скачивания текстов");
    const auto selected=toc_->selectionModel()->selectedRows(0).size();
    const auto selectedRows=toc_->selectionModel()->selectedRows(0);
    const int chapterRow=selectedRows.size()==1?selectedRows.front().row():-1;
    manualText_->setEnabled(source && chapterRow>=0 && chapterRow<chapterRows_.size()
        && (chapterRows_[chapterRow].toObject()["parse_status"]=="saved"
            || chapterRows_[chapterRow].toObject()["parse_status"]=="fuul_toc"));
    manualText_->setToolTip("Вставить текст главы из оглавления или редактировать сохранённую ручную копию");
    const bool canTranslate=window && loaded_ && sourceLoaded_ && !failed_ && !controlPending_
        && chapterRow>=0 && chapterRow<chapterRows_.size()
        && window->translationAvailable(chapterRows_[chapterRow].toObject(),account_,project_);
    const bool batch=window && window->batchMode();
    const bool canBatch=batch && loaded_ && sourceLoaded_ && !failed_ && !controlPending_
        && window->batchAvailable(selectedBatchRows(),account_,project_,selectedSource());
    const bool canReview=batch && loaded_ && sourceLoaded_ && !failed_ && !controlPending_
        && window->batchReviewAvailable(selectedBatchRows(),account_,project_,selectedSource());
    const bool liveBatch=batch && window->liveBatchPilot();
    const bool webAvailable=window && loaded_ && sourceLoaded_ && !failed_ && !controlPending_
        && window->aiStudioAvailable();
    translationBackend_->setEnabled(webAvailable);
    const bool web=translationBackend_->currentIndex()==1;
    const bool canWeb=webAvailable && window->aiStudioSelection(selectedBatchRows(),selectedSource());
    translate_->setEnabled(web?canWeb:(batch?(liveBatch?canReview:canBatch):canTranslate));
    batchReview_->setEnabled(!web && canReview);
    batchRecovery_->setEnabled(!web && liveBatch && loaded_ && sourceLoaded_ && !failed_ && !controlPending_
        && window->batchRecoveryAvailable(account_,project_,selectedSource()));
    batchRecovery_->setToolTip("Только локальные операции с сохранённым заданием; без запросов Gemini");
    translate_->setToolTip(batch?(liveBatch?"Gemini: выбор модели, ключей, проверка и отдельное утверждение задания":
        (canBatch?"Записанный пакет; возобновление по журналу":"Выберите все главы подготовленного пакета")):(canTranslate?(window->liveTranslationPilot()?
        "Gemini: испытание одной главы с явным подтверждением":"Испытание одной главы на записанном ответе, без Gemini API"):
        "Рабочий перевод пока не допущен"));
    if (web) translate_->setToolTip("AI Studio Web: перевод через Chrome; черновики и сохранение в БД без перезаписи");
    const bool publicationLab=window && window->publicationLabMode();
    const bool publicationWorkspace=window && window->workspacePublicationMode();
    const bool rulateRead=writable && publicationWorkspace && account_>0 && project_>0;
    openRulate_->setEnabled(rulateRead && url_->text().startsWith("https://tl.rulate.ru/book/"));
    openRulate_->setToolTip("Открыть книгу через сохранённый Chrome-профиль её владельца после проверки ID аккаунта");
    exportBook_->setEnabled(writable && window->workspaceRegistry() && account_>0 && project_>0);
    exportBook_->setToolTip("Сохранить локальные тексты, историю, метаданные и обложку в ZIP без запросов к Rulate");
    discoverSource_->setEnabled(rulateRead);
    discoverSource_->setToolTip("Прочитать поле оригинала в свойствах книги через аккаунт владельца");
    rulateToc_->setEnabled(rulateRead);
    rulateTexts_->setEnabled(rulateRead);
    rulateAds_->setEnabled(rulateRead);
    if (metrics_) metrics_->setAdvertisingAccess(writable && window->workspaceRegistry() && account_>0 && project_>0,rulateRead);
    rulateAds_->setToolTip("Обновить рекламу в выбранных, бесплатных или устаревших главах; текст книги не заменяется");
    const auto selectedRemote=rulate_->selectionModel()->selectedRows(0).size();
    for (auto *button:{reuploadFile_,reuploadLinked_}) {
        button->setEnabled(rulateRead && selectedRemote>0 && selectedRemote<=32);
        button->setToolTip("Заменить только выбранные существующие главы после проверки старого текста и резервной копии");
    }
    rulateToc_->setToolTip("Сверить оглавление, без удаления и изменения глав на сайте");
    rulateTexts_->setToolTip("Собрать только отсутствующие тексты; остановка в окне сбора");
    preview_->setEnabled(loaded_ && sourceLoaded_ && !failed_ && !controlPending_
        && selectedSource()>0 && account_>0
        && ((publicationLab||publicationWorkspace)?window->collectionIdle():(selected>0 && selected<=256)));
    publish_->setEnabled(preview_->isEnabled() && publicationWorkspace);
    publish_->setToolTip("Открыть рабочий план выкладки с проверкой и подтверждением");
    preview_->setText(publicationLab?"Rulate / Boosty — испытание":
        (publicationWorkspace?"Rulate / Boosty — подготовка":"Проверить план выкладки"));
    preview_->setToolTip(publicationLab?"Только изолированное испытание на имитируемых ответах":
        (publicationWorkspace?"Проверить план, опубликовать выбранные главы Rulate или экспортировать тексты":
         "Только локальный план для явно выбранных глав; без отправки на Rulate"));
    collect_->setEnabled(canCollect);
    collect_->setToolTip(canCollect?"Сверить оглавление и собрать отсутствующие оригиналы":"Сборщик для этого источника пока не подключён");
    lifecycle_->setToolTip(writable?"Локальное состояние проекта":"Только чтение");
    for (auto *button:{link_,unlink_})
        button->setToolTip(writable?"Ручная связь сохранённых глав; без действий на сайте":"Только чтение");
}

void ProjectCard::deleteProject() {
    auto *window=dynamic_cast<Window*>(parentWidget());
    if (!window || !deleteProject_->isEnabled() || !glossary_->canClose()) return;
    if (QMessageBox::question(this,"Удалить локальный проект",
        QString("Удалить проект #%1 и его локальные привязки, переводы и оглавление? "
                "Перед удалением FUUL создаст проверенную резервную копию базы. "
                "Книга на Rulate, Boosty и исходные каталоги не удаляются.").arg(project_),
        QMessageBox::Yes|QMessageBox::No,QMessageBox::No)!=QMessageBox::Yes) return;
    controlPending_=true;
    updateControls();
    setEnabled(false);
    status_->setText("Проверка и резервная копия перед удалением…");
    const auto finish=[self=QPointer<ProjectCard>(this)](bool saved) {
        if (!self) return;
        self->controlPending_=false;
        self->setEnabled(true);
        if (saved) {
            self->QDialog::accept();
            return;
        }
        self->status_->setText("Удаление отклонено: проверьте резервное копирование, очередь и незавершённые операции.");
        self->updateControls();
    };
    if (!window->saveProjectControl({{"op","project_delete"},{"account",account_},{"id",project_},
        {"source",0},{"url",url_->text()},{"consent","DELETE_LOCAL_PROJECT"}},finish)) finish(false);
}

void ProjectCard::addPublicSource() {
    if (!addSource_->isEnabled()) return;
    bool ok=false;
    QString suggested;
    for (const auto &value:sourceRows_) {
        const auto row=value.toObject();
        if (row["discovered_only"].toInteger()!=0) { suggested=row["source_url"].toString(); break; }
    }
    const auto url=QInputDialog::getText(this,"Добавить источник",
        "Ссылка на книгу: 69shuba.com, 101kanshu.com, 101kks.com, twkan.com, twbook.cc, greatlyname.com, qidiy.com, ixdzs.tw, ixdzs8.com, timotxt.com, quanben-xiaoshuo.com, nana00.com, ttks.tw, ffxs8.com, fictionzone.net, m.xqishuta.net, biquge.tw, pinellianovel.com, seyuwen.com, westnovel.com, xxbiqu.com, wtr-lab.com, m.u9mm.com, m.po18cg.com, quanben5.com, shubaowb.com, sudugu.org, banxianovel.com, banxiatw.com.\n"
        "Только привязка. Оглавление и тексты собираются отдельно.",
        QLineEdit::Normal,suggested,&ok).trimmed();
    if (!ok || url.isEmpty()) return;
    submitControl({{"op","source_add"},{"source",0},{"url",url}},selectedSource());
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

void ProjectCard::discoverSource() {
    auto *window=dynamic_cast<Window*>(parentWidget());
    if (!window || !discoverSource_->isEnabled()) return;
    if (!window->syncWorkspaceRulate(account_,project_,false,this,false,true)) return;
    refreshSource_=selectedSource();
    loaded_=false;
    sourceLoaded_=false;
    updateControls();
    request();
}

void ProjectCard::collectSourceToc() {
    auto *window=dynamic_cast<Window*>(parentWidget());
    const auto row=sources_->currentRow();
    if (!window || !sourceToc_->isEnabled() || row<0 || row>=sourceRows_.size()) return;
    const auto source=sourceRows_[row].toObject();
    if (!window->syncPublicSourceToc(source,account_,project_,this)) return;
    refreshSource_=source["id"].toInteger();
    loaded_=false;
    sourceLoaded_=false;
    updateControls();
    request();
}

void ProjectCard::collectText() {
    auto *window=dynamic_cast<Window*>(parentWidget());
    const auto row=sources_->currentRow();
    if (!window || !collect_->isEnabled() || row<0 || row>=sourceRows_.size()) return;
    const auto source=sourceRows_[row].toObject();
    const bool publicSource=window->publicCollectionAvailable(source);
    QList<qint64> indexes;
    for (const auto &value:selectedIds(toc_,chapterRows_,"chapter_index"))
        indexes.append(value.toInteger());
    if (indexes.isEmpty() && !toc_->selectionModel()->selectedRows(0).isEmpty()) return;
    if (indexes.isEmpty() && !publicSource) {
        const auto count=source["toc_count"].toInteger();
        if (count<1 || count>9) return;
        for (qint64 index=1;index<=count;++index) indexes.append(index);
    }
    const auto id=source["id"].toInteger();
    const auto finish=[self=QPointer<ProjectCard>(this),id](bool confirmed,bool cancelled) {
        if (!self) return;
        self->controlPending_=false;
        self->setEnabled(true);
        if (!confirmed || cancelled) {
            self->status_->setText(confirmed?"Сбор отменён, главы не записаны":
                                   "HOLD: результат сборщика не подтверждён");
            self->updateControls();
            return;
        }
        self->refreshSource_=id;
        self->loaded_=false;
        self->sourceLoaded_=false;
        self->updateControls();
        self->request();
    };
    if (publicSource) {
        if (!window->startPublicCollection(source,account_,project_,finish)) return;
        controlPending_=true;
        updateControls();
        setEnabled(false);
        return;
    }
    controlPending_=true;
    updateControls();
    setEnabled(false);
    if (!window->startCollection(source,account_,project_,indexes,finish)) finish(false,false);
}

void ProjectCard::previewPublication() {
    if (!preview_->isEnabled()) return;
    const auto selected=selectedIds(toc_,chapterRows_,"chapter_index");
    auto *window=dynamic_cast<Window*>(parentWidget());
    if (window && window->publicationLabMode()) {
        const auto source=selectedSource();
        if (!window->openPublicationLab(account_,project_,source,selected,this)) return;
        refreshSource_=source;
        loaded_=false;
        sourceLoaded_=false;
        updateControls();
        request();
        return;
    }
    if (window && window->workspacePublicationMode()) {
        const auto source=selectedSource();
        if (window->openWorkspacePublication(account_,project_,source,selected,this)) {
            refreshSource_=source;
            loaded_=false;
            sourceLoaded_=false;
            updateControls();
            request();
        }
        return;
    }
    if (selected.isEmpty() || selected.size()>256) return;
    auto *dialog=new PublicationDialog(backend_,database_,account_,project_,selectedSource(),selected,this);
    dialog->setAttribute(Qt::WA_DeleteOnClose);
    dialog->open();
}

void ProjectCard::syncRulate(bool texts) {
    auto *window=dynamic_cast<Window*>(parentWidget());
    if (!window || !(texts?rulateTexts_:rulateToc_)->isEnabled()) return;
    const auto source=selectedSource();
    if (!window->syncWorkspaceRulate(account_,project_,texts,this)) return;
    refreshSource_=source;
    loaded_=false;
    sourceLoaded_=false;
    updateControls();
    request();
}

void ProjectCard::reuploadSelected(bool file) {
    auto *window=dynamic_cast<Window*>(parentWidget());
    if (!window || !(file?reuploadFile_:reuploadLinked_)->isEnabled()) return;
    const auto ids=selectedIds(rulate_,rulateRows_,"rulate_chapter_id");
    const auto source=selectedSource();
    if (ids.isEmpty() || !window->reuploadWorkspaceRulate(account_,project_,ids,file,this)) return;
    refreshSource_=source;
    loaded_=false;
    sourceLoaded_=false;
    updateControls();
    request();
}

void ProjectCard::maintainAds() {
    auto *window=dynamic_cast<Window*>(parentWidget());
    if (!window || !rulateAds_->isEnabled()) return;
    const auto source=selectedSource();
    const auto ids=selectedIds(rulate_,rulateRows_,"rulate_chapter_id");
    if (!window->maintainWorkspaceAds(account_,project_,ids,this)) return;
    if (metrics_) metrics_->refreshAdvertising();
    refreshSource_=source;
    loaded_=false;
    sourceLoaded_=false;
    updateControls();
    request();
}
