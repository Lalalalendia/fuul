//! Individual source-monitor setting. Backend, not checkbox state, is authoritative.
#include "project_card.h"
#include "window.h"
#include <QSignalBlocker>

bool ProjectCard::monitorToggleAvailable(const QJsonObject &source) const {
    const auto *window=dynamic_cast<Window*>(parentWidget());
    if (!window || !window->workspaceRegistry() || !window->fixtureWritable()
        || !window->loaded() || !loaded_ || failed_ || controlPending_
        || account_<=0 || source["id"].toInteger()<=0
        || source["project_id"].toInteger()!=project_ || source["discovered_only"].toInteger()!=0) return false;
    // Always permit turning off an existing legacy flag, even if its layout
    // is not supported. Turning on requires a local, active supported source.
    if (source["auto_check"].toInteger()==1) return true;
    const QStringList domains{"69shuba.com","www.69shuba.com","101kanshu.com",
        "www.101kanshu.com","101kks.com","www.101kks.com"};
    return lifecycleState_=="active" && source["source_book_id"].toInteger()>0
        && source["catalog_kind"].toString().isEmpty()
        && domains.contains(source["domain"].toString())
        && source["source_url"].toString().startsWith("https://");
}

void ProjectCard::updateMonitorControls() {
    const QSignalBlocker blocker(sources_);
    for (int row=0; row<sources_->rowCount() && row<sourceRows_.size(); ++row) {
        auto *item=sources_->item(row,2);
        if (!item) continue;
        const auto source=sourceRows_[row].toObject();
        auto flags=item->flags() & ~Qt::ItemIsUserCheckable;
        if (monitorToggleAvailable(source)) flags|=Qt::ItemIsUserCheckable;
        item->setFlags(flags);
        QString hint=flags.testFlag(Qt::ItemIsUserCheckable)
            ? "Разрешить фоновую проверку этого источника. Глобальный мониторинг включается отдельно."
            : "Только чтение: требуется активный локальный источник поддерживаемого сайта.";
        const auto next=source["next_check_at"].toString();
        if (!next.isEmpty()) hint+="\nСледующая проверка (UTC): "+next;
        const auto last=source["last_checked_at"].toString();
        if (!last.isEmpty()) hint+="\nПоследняя проверка (UTC): "+last;
        if (source["consecutive_errors"].toInteger()>0)
            hint+="\nОшибок подряд: "+QString::number(source["consecutive_errors"].toInteger());
        item->setToolTip(hint);
    }
}

void ProjectCard::changeSourceMonitor(QTableWidgetItem *item) {
    if (!item || item->column()!=2 || item->row()<0 || item->row()>=sourceRows_.size()) return;
    const auto source=sourceRows_[item->row()].toObject();
    const bool before=source["auto_check"].toInteger()==1;
    const bool after=item->checkState()==Qt::Checked;
    if (before==after) return;
    {
        const QSignalBlocker blocker(sources_);
        item->setCheckState(before?Qt::Checked:Qt::Unchecked);
    }
    if (!monitorToggleAvailable(source)) return;
    const auto id=source["id"].toInteger();
    submitControl({{"op","source_monitor_flag"},{"source",id},
        {"expected",before},{"enabled",after}},id);
}
