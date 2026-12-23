#include "card_quality.h"
#include "card_log.h"
#include <QJsonDocument>
#include <algorithm>

namespace {
constexpr int pageSize = 300;
int severity(const QString &v) {
    if (v == "critical" || v == "error") return 0;
    if (v == "high") return 1;
    if (v == "medium" || v == "warn" || v == "warning") return 2;
    if (v == "low") return 3;
    if (v == "ok") return 9;
    return 5;
}
}

CardQuality::CardQuality(QTabWidget *tabs,const QString &backend,const QString &database,
                         qint64 account,qint64 project,CardLog *log,QObject *parent)
    : QObject(parent),backend_(backend),database_(database),account_(account),project_(project),log_(log) {
    tabs->addTab(buildConsistency(),"Единообразие");
    tabs->addTab(buildReview(),"Перепроверка");
    process_ = new OwnedReadProcess(this);
    timeout_ = new QTimer(this);
    timeout_->setSingleShot(true);
    connect(timeout_,&QTimer::timeout,this,[this]{abort("Превышено время проверки");});
    connect(process_,qOverload<int,QProcess::ExitStatus>(&QProcess::finished),this,&CardQuality::receive);
    connect(process_,&QProcess::errorOccurred,this,[this](QProcess::ProcessError error){
        if (running_ && error == QProcess::FailedToStart) fail("Не удалось запустить локальную проверку");
    });
    connect(process_,&QProcess::readyReadStandardError,this,[this]{process_->readAllStandardError();});
    connect(process_,&QProcess::readyReadStandardOutput,this,[this]{
        if (process_->bytesAvailable() > 64*1024*1024) abort("Превышен размер результата проверки");
    });
}

void CardQuality::setSummary(const QJsonObject &counts,qsizetype glossaryTerms) {
    if (running_) abort("Данные карточки изменились");
    clearConsistency();
    findings_.clear();
    page_=0;
    render();
    counts_ = counts;
    glossaryTerms_ = glossaryTerms;
    ready_ = counts["review_chapters"].isDouble();
    const auto translated = counts["translated_chapters"].toInteger();
    const auto aligned = counts["aligned_chapters"].toInteger();
    const auto review = counts["review_chapters"].toInteger();
    const auto stats = QString("Терминов: %1 · переведённых глав: %2 · глав с ID ревизии: %3. ")
        .arg(glossaryTerms).arg(translated).arg(aligned);
    if (!glossaryTerms) termSummary_->setText(stats+"Глоссарий пуст.");
    else if (!aligned) termSummary_->setText(stats+"Нет глав с alignment provenance.");
    else termSummary_->setText(stats+"Наличие ID ревизии не подтверждает корректность provenance.");
    termStatus_->setText(glossaryTerms_ && review>0?"Готово к проверке":"Недостаточно данных");
    termStart_->setEnabled(ready_ && !running_ && glossaryTerms_>0 && review>0);
    reviewSummary_->setText(QString("Переведённых глав: %1. Быстрая проверка пересчитывается без сохранения QC-кэша.").arg(review));
    quick_->setEnabled(ready_ && !running_ && review > 0);
}

void CardQuality::invalidate() {
    findings_.clear();
    page_ = 0;
    render();
    reviewSummary_->setText("Снимок устарел — перечитайте данные");
    ready_ = false;
    quick_->setEnabled(false);
    clearConsistency();
    termStart_->setEnabled(false);
    termStatus_->setText("Данные карточки недоступны");
    if (running_) abort("Данные карточки недоступны");
}

void CardQuality::setBusy(bool busy) {
    running_ = busy;
    quick_->setEnabled(ready_ && !busy && counts_["review_chapters"].toInteger() > 0);
    stop_->setEnabled(busy && !consistencyRunning_);
    progress_->setVisible(busy && !consistencyRunning_);
    termStart_->setEnabled(ready_ && !busy && glossaryTerms_>0 && counts_["review_chapters"].toInteger()>0);
    termStop_->setEnabled(busy && consistencyRunning_);
    termProgress_->setVisible(busy && consistencyRunning_);
    if (!busy) consistencyRunning_=false;
    updateChapterActions();
}

void CardQuality::start() {
    if (!ready_ || running_ || process_->state() != QProcess::NotRunning) return;
    abortReason_.clear();
    consistencyRunning_=false;
    findings_.clear();
    page_ = 0;
    render();
    setBusy(true);
    reviewSummary_->setText("Быстрая проверка…");
    log_->record("info","Качество","Быстрая проверка запущена","Локальный снимок · без записи");
    process_->setProgram(backend_);
    process_->setArguments({"--card-quick-review",database_,QString::number(account_),QString::number(project_)});
    timeout_->start(120000);
    process_->start();
}

void CardQuality::abort(const QString &reason) {
    if (!running_) return;
    abortReason_ = reason;
    if (process_->state() != QProcess::NotRunning) process_->kill();
    else fail(reason);
}
void CardQuality::fail(const QString &reason) {
    timeout_->stop();
    const bool consistency=consistencyRunning_;
    setBusy(false);
    if (consistency) {
        clearConsistency();
        termStatus_->setText(reason);
        termSummary_->setText("Подтверждённый результат не получен");
    } else reviewSummary_->setText(reason);
    const auto stopped = reason == "Проверка остановлена";
    log_->record(stopped ? "warning" : "error","Качество",reason,"Результаты не приняты");
}
void CardQuality::receive(int code,QProcess::ExitStatus status) {
    if (!running_) return;
    timeout_->stop();
    if (!abortReason_.isEmpty()) { fail(abortReason_); return; }
    const auto bytes = process_->readAllStandardOutput();
    QJsonParseError error;
    const auto doc = QJsonDocument::fromJson(bytes,&error);
    const auto value = doc.object();
    if (code != 0 || status != QProcess::NormalExit || bytes.size() > 64*1024*1024 ||
        error.error != QJsonParseError::NoError || !doc.isObject() ||
        value["account_id"].toInteger(-1) != account_ || value["project_id"].toInteger() != project_ ||
        value["cache_written"]!=QJsonValue(false)) {
        fail(consistencyRunning_?"Не удалось завершить проверку терминов":"Не удалось завершить быструю проверку");
        return;
    }
    if (consistencyRunning_) {
        if (!finishConsistency(value)) fail("Не удалось подтвердить результат проверки терминов");
        return;
    }
    if (value["mode"]!="quick" || !value["findings"].isArray()) {
        fail("Не удалось завершить быструю проверку");
        return;
    }
    for (const auto &item : value["findings"].toArray()) findings_.append(item.toObject());
    std::stable_sort(findings_.begin(),findings_.end(),[](const QJsonObject &a,const QJsonObject &b){
        const auto x = severity(a["severity"].toString()), y = severity(b["severity"].toString());
        if (x != y) return x < y;
        const auto i = a["chapter_index"].toInteger(), j = b["chapter_index"].toInteger();
        if (i != j) return i < j;
        return a["code"].toString() < b["code"].toString();
    });
    setBusy(false);
    page_ = 0;
    render();
    const auto summary = QString("Быстрая: проверено %1 из %2 глав · проблем: %3 · QC-кэш не изменён")
        .arg(value["checked"].toInteger()).arg(value["chapters"].toInteger()).arg(findings_.size());
    reviewSummary_->setText(summary);
    log_->record(findings_.isEmpty() ? "success" : "warning","Качество","Быстрая проверка завершена",summary);
}

void CardQuality::render() {
    const auto pages = qMax(1,(int(findings_.size())+pageSize-1)/pageSize);
    page_ = qBound(0,page_,pages-1);
    reviewTable_->setRowCount(0);
    for (int i=page_*pageSize;i<qMin((page_+1)*pageSize,int(findings_.size()));++i) {
        const auto &finding = findings_[i];
        const auto row = reviewTable_->rowCount();
        reviewTable_->insertRow(row);
        const auto number = finding["chapter_index"].toInteger();
        const auto title = finding["chapter_title"].toString().trimmed();
        const QStringList values{"Быстрая",QString::number(finding["project_source_id"].toInteger()),
            title.isEmpty() ? QString("Глава %1").arg(number) : QString("%1. %2").arg(number).arg(title),
            finding["code"].toString(),finding["severity"].toString(),
            finding["message"].toString(),finding["translation_excerpt"].toString()};
        for (int col=0;col<values.size();++col) {
            auto *item = new QTableWidgetItem(values[col]);
            item->setFlags(item->flags() & ~Qt::ItemIsEditable);
            if (col==0) {
                item->setData(Qt::UserRole,finding["project_source_id"].toInteger());
                item->setData(Qt::UserRole+1,number);
            }
            reviewTable_->setItem(row,col,item);
        }
    }
    pageLabel_->setText(QString("%1 / %2 · проблем: %3")
        .arg(findings_.isEmpty()?0:page_+1).arg(findings_.isEmpty()?0:pages).arg(findings_.size()));
    prev_->setEnabled(page_>0);
    next_->setEnabled(page_+1<pages);
    details_->clear();
    updateChapterActions();
}

void CardQuality::showDetail() {
    updateChapterActions();
    const int row = reviewTable_->currentRow();
    const int index = page_*pageSize+row;
    if (row<0 || index>=findings_.size()) { details_->clear(); return; }
    const auto &finding = findings_[index];
    details_->setPlainText(QString("Слой: Быстрая\nКод: %1\nВажность: %2\nОписание: %3\n\nDETAILS:\n%4")
        .arg(finding["code"].toString(),finding["severity"].toString(),finding["message"].toString(),
             QString::fromUtf8(QJsonDocument(finding["details"].toObject()).toJson(QJsonDocument::Indented))));
}

namespace {
QTableWidgetItem *selectedChapterItem(QTableWidget *table) {
    if (!table || !table->selectionModel()) return nullptr;
    const auto selected=table->selectionModel()->selectedRows(0);
    if (selected.size()!=1) return nullptr;
    auto *item=table->item(selected.front().row(),0);
    return item && item->data(Qt::UserRole).toLongLong()>0 &&
        item->data(Qt::UserRole+1).toLongLong()>0?item:nullptr;
}
}

void CardQuality::setChapterAction(std::function<void(qint64,qint64)> action) {
    chapterAction_=std::move(action);
    updateChapterActions();
}

void CardQuality::updateChapterActions() {
    const bool ready=ready_ && !running_ && bool(chapterAction_);
    if (reviewOpen_) reviewOpen_->setEnabled(ready && selectedChapterItem(reviewTable_));
    if (evidenceOpen_) evidenceOpen_->setEnabled(ready && selectedChapterItem(termEvidence_));
}

void CardQuality::openSelectedChapter(QTableWidget *table) {
    const auto *item=selectedChapterItem(table);
    if (!ready_ || running_ || !chapterAction_ || !item) return;
    chapterAction_(item->data(Qt::UserRole).toLongLong(),item->data(Qt::UserRole+1).toLongLong());
}
