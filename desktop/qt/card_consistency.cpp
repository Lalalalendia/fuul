#include "card_quality.h"
#include "card_log.h"
#include <QSignalBlocker>

namespace {
constexpr int termPageSize=150, evidencePageSize=50;

qint64 number(const QJsonObject &row,const QString &key) {
    return row[key].toInteger(-1);
}

QString statusText(const QString &state) {
    if (state=="matched") return "Совпадение";
    if (state=="review") return "Проверить";
    if (state=="excluded") return "Исключён";
    return "Не обнаружен";
}

void addRow(QTableWidget *table,const QStringList &values,int index=-1) {
    const auto row=table->rowCount();
    table->insertRow(row);
    for (int col=0;col<values.size();++col) {
        auto *item=new QTableWidgetItem(values[col]);
        if (col==0) item->setData(Qt::UserRole,index);
        item->setToolTip(values[col]);
        table->setItem(row,col,item);
    }
}

bool validTerm(const QJsonObject &row,qint64 checked) {
    const auto total=number(row,"occurrences"), matched=number(row,"matched"), review=number(row,"review"),
        chapters=number(row,"chapters");
    const auto state=row["status"].toString();
    if (!row["original"].isString() || row["original"].toString().isEmpty() ||
        !row["canonical"].isString() || total<0 || total>2000000 || matched<0 ||
        matched>total || review!=total-matched || chapters<0 || chapters>checked ||
        number(row,"omitted")<0 || !row["forms"].isArray() || row["forms"].toArray().size()>64 ||
        !row["evidence"].isArray() || row["evidence"].toArray().size()>200) return false;
    if (state=="review" ? review<=0 : state=="matched" ? total<=0 || review!=0 :
        (state!="not_observed" && state!="excluded") || total!=0) return false;
    for (const auto &item:row["forms"].toArray()) {
        const auto form=item.toObject();
        if (!form["form"].isString() || number(form,"count")<=0) return false;
    }
    for (const auto &item:row["evidence"].toArray()) {
        const auto edge=item.toObject();
        const auto n=number(edge,"occurrences"), m=number(edge,"matched");
        if (number(edge,"source")<=0 || number(edge,"chapter")<=0 ||
            n<=0 || m<0 || m>n || edge["status"]!=(m==n?"matched":"review") ||
            !edge["original_excerpt"].isString() || !edge["translation_excerpt"].isString() ||
            !edge["form"].isString()) return false;
    }
    return true;
}
}

void CardQuality::clearConsistency() {
    terms_={};
    checkedTermsChapters_=termPage_=evidencePage_=0;
    renderTerms();
}

void CardQuality::startConsistency() {
    if (!ready_ || running_ || glossaryTerms_<=0 || counts_["review_chapters"].toInteger()<=0 ||
        process_->state()!=QProcess::NotRunning) return;
    abortReason_.clear();
    clearConsistency();
    consistencyRunning_=true;
    setBusy(true);
    termStatus_->setText("Выполняется…");
    termSummary_->setText("Сверка актуальных ревизий и глоссария");
    log_->record("info","Качество","Проверка терминов запущена","Локальный снимок · без записи");
    process_->setProgram(backend_);
    process_->setArguments({"--card-term-consistency",database_,QString::number(account_),QString::number(project_)});
    timeout_->start(120000);
    process_->start();
}

bool CardQuality::finishConsistency(const QJsonObject &value) {
    if (value["mode"]=="term_consistency" && value["status"]=="glossary_conflict") {
        if (!value["terms"].isArray() || !value["terms"].toArray().isEmpty() ||
            value.contains("checked") || value.contains("chapters")) return false;
        setBusy(false);
        clearConsistency();
        termStatus_->setText("Конфликт глоссария");
        termSummary_->setText("JSON и SQLite различаются. Сначала согласуйте глоссарий; проверка не выполнялась.");
        log_->record("warning","Качество","Конфликт глоссария","Проверка терминов не выполнена; данные не изменены");
        return true;
    }
    const auto chapters=number(value,"chapters"), checked=number(value,"checked"), unknown=number(value,"unverified");
    if (value["mode"]!="term_consistency" || chapters<0 || chapters>20000 || checked<0 ||
        checked>chapters || unknown!=chapters-checked || !value["terms"].isArray()) return false;
    const auto terms=value["terms"].toArray();
    if (terms.size()>4096) return false;
    int review=0, excluded=0;
    qint64 omitted=0;
    for (const auto &item:terms) {
        const auto row=item.toObject();
        if (!item.isObject() || !validTerm(row,checked)) return false;
        review+=row["status"]=="review";
        excluded+=row["status"]=="excluded";
        omitted+=number(row,"omitted");
    }
    setBusy(false);
    terms_=terms;
    checkedTermsChapters_=static_cast<int>(checked);
    termPage_=evidencePage_=0;
    renderTerms();
    const auto summary=QString("Проверено %1 из %2 глав · без подтверждённой привязки: %3 · терминов: %4 · проверить: %5 · исключено: %6")
        .arg(checked).arg(chapters).arg(unknown).arg(terms_.size()).arg(review).arg(excluded)
        +(omitted?QString(" · фрагменты сверх лимита: %1").arg(omitted):QString());
    termSummary_->setText(summary);
    termStatus_->setText(checked==0?"Нет проверенных глав":unknown?"Частичный результат":"Проверка завершена");
    log_->record(unknown || review || excluded?"warning":"success","Качество","Проверка терминов выполнена",summary);
    return true;
}

void CardQuality::renderTerms() {
    if (!termTable_ || !termEvidence_) return;
    QList<int> visible;
    const auto search=termSearch_->text().trimmed();
    for (int i=0;i<terms_.size();++i) {
        const auto row=terms_[i].toObject();
        if (termIssues_->isChecked() && row["status"]!="review") continue;
        if (!(row["original"].toString()+" "+row["canonical"].toString()).contains(search,Qt::CaseInsensitive)) continue;
        visible.append(i);
    }
    const auto pages=qMax(1,(int(visible.size())+termPageSize-1)/termPageSize);
    termPage_=qBound(0,termPage_,pages-1);
    {
        const QSignalBlocker blocker(termTable_);
        termTable_->setRowCount(0);
        for (int pos=termPage_*termPageSize;pos<qMin((termPage_+1)*termPageSize,int(visible.size()));++pos) {
            const auto index=visible[pos];
            const auto row=terms_[index].toObject();
            QStringList forms;
            for (const auto &entry:row["forms"].toArray()) {
                const auto form=entry.toObject();
                forms.append(QString("%1 (%2)").arg(form["form"].toString()).arg(number(form,"count")));
            }
            const auto state=checkedTermsChapters_==0 && row["status"]!="excluded"?"Нет данных":statusText(row["status"].toString());
            addRow(termTable_,{state,row["original"].toString(),row["canonical"].toString(),forms.join(", "),
                QString::number(number(row,"matched")),QString::number(number(row,"review")),
                QString::number(number(row,"occurrences")),QString::number(number(row,"chapters"))},index);
        }
        if (termTable_->rowCount()) termTable_->selectRow(0);
    }
    termPageLabel_->setText(QString("%1 / %2 · терминов: %3").arg(visible.isEmpty()?0:termPage_+1)
        .arg(visible.isEmpty()?0:pages).arg(visible.size()));
    termPrev_->setEnabled(termPage_>0);
    termNext_->setEnabled(termPage_+1<pages);
    evidencePage_=0;
    renderEvidence();
}

void CardQuality::renderEvidence() {
    termEvidence_->setRowCount(0);
    const auto *selected=termTable_->item(termTable_->currentRow(),0);
    const auto index=selected?selected->data(Qt::UserRole).toInt():-1;
    const auto term=index>=0 && index<terms_.size()?terms_[index].toObject():QJsonObject{};
    const auto rows=term["evidence"].toArray();
    const auto pages=qMax(1,(int(rows.size())+evidencePageSize-1)/evidencePageSize);
    evidencePage_=qBound(0,evidencePage_,pages-1);
    for (int i=evidencePage_*evidencePageSize;i<qMin((evidencePage_+1)*evidencePageSize,int(rows.size()));++i) {
        const auto row=rows[i].toObject();
        addRow(termEvidence_,{QString("#%1 / %2").arg(number(row,"source")).arg(number(row,"chapter")),
            statusText(row["status"].toString()),row["original_excerpt"].toString(),
            row["translation_excerpt"].toString(),row["form"].toString(),
            QString("%1 / %2").arg(number(row,"matched")).arg(number(row,"occurrences"))});
        auto *identity=termEvidence_->item(termEvidence_->rowCount()-1,0);
        identity->setData(Qt::UserRole,number(row,"source"));
        identity->setData(Qt::UserRole+1,number(row,"chapter"));
    }
    updateChapterActions();
    evidencePrev_->setEnabled(evidencePage_>0);
    evidenceNext_->setEnabled(evidencePage_+1<pages);
    evidencePageLabel_->setText(QString("%1 / %2").arg(rows.isEmpty()?0:evidencePage_+1).arg(rows.isEmpty()?0:pages));
    termHint_->setText(term.isEmpty()?"Выберите термин":
        QString("%1 → %2 · фрагментов: %3 · не показано сверх лимита: %4")
            .arg(term["original"].toString(),term["canonical"].toString()).arg(rows.size()).arg(number(term,"omitted")));
}
