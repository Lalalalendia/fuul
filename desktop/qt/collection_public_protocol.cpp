//! Source collection adds an explicit network admission and partial read receipt.
#include "collection_dialog.h"
#include <QJsonArray>
#include <QLabel>
#include <QProgressBar>
#include <QPushButton>

void CollectionDialog::publicEvent(const QJsonObject &message) {
    const auto stage=message["event"].toString();
    if (stage=="source_finished") {
        if (message["source"].toInteger(-1)!=sourceId_ || message["total"].toInteger(-1)!=total_) {
            fault();
            return;
        }
        terminal_=message;
        return;
    }
    const auto done=message["done"].toInteger(-1);
    if (stopSent_ || commitAdmitted_ || message["total"].toInteger(-1)!=total_) { fault(); return; }
    if (stage=="source_collection" && last_==-1 && done==0) {
        last_=0;
        status_->setText("Сверка утверждённого оглавления…");
    } else if (stage=="source_capture" && last_>=0 && done==last_+1 && done<=total_) {
        last_=static_cast<int>(done);
        progress_->setValue(last_);
        if (!stopRequested_) status_->setText(QString("Прочитано %1 из %2 глав").arg(last_).arg(total_));
    } else if (stage=="source_commit" && last_>0 && done==last_) {
        if (!stopRequested_) {
            commitAdmitted_=true;
            stop_->setEnabled(false);
            status_->setText("Запись подтверждённых оригиналов в локальную базу…");
        }
    } else { fault(); return; }
    const QByteArray reply=stopRequested_?"cancel\n":"continue\n";
    if (stopRequested_) stopSent_=true;
    if (process_.write(reply)!=reply.size()) fault();
}

bool CollectionDialog::publicReceipt(bool receipt) {
    if (!receipt || sourceId_<=0 || sourceIndexes_.size()!=total_ || last_<0
        || terminal_["event"]!="source_finished") return false;
    const auto state=terminal_["status"].toString();
    const auto result=terminal_["result"].toObject();
    const auto rows=result["inserted"].toArray();
    cancelled_=state=="CANCELLED" && stopSent_ && !commitAdmitted_ && rows.isEmpty();
    if (cancelled_) return true;
    if (!commitAdmitted_) return state=="REVIEW_REQUIRED" && last_==0 && rows.isEmpty();
    if (stopSent_ || rows.size()!=last_ || last_<=0 || last_>total_) return false;
    for (int i=0;i<rows.size();++i)
        if (rows[i].toInteger(-1)!=sourceIndexes_[i]) return false;
    return (state=="FINISHED" && last_==total_) || (state=="REVIEW_REQUIRED" && last_<total_);
}

void CollectionDialog::renderPublicTerminal() {
    if (!confirmed_) {
        status_->setText("Результат не подтверждён. Проверьте локальный источник перед повторным запуском.");
        return;
    }
    if (cancelled_) {
        status_->setText("Отменено: новые главы не записаны.");
        return;
    }
    const auto count=terminal_["result"].toObject()["inserted"].toArray().size();
    status_->setText(QString("Сохранено новых глав: %1 из %2. %3").arg(count).arg(total_)
        .arg(terminal_["status"]=="FINISHED"?"Сбор завершён.":
            "Остановлено на недоступной или неопределённой странице; остальные главы не запрашивались."));
}
