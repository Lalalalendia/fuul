#include "project_card.h"
#include "window.h"
#include "card_glossary.h"
#include "card_quality.h"
#include "card_log.h"
#include <QHash>
#include <QColor>
#include <QBrush>
#include <QDateTime>
#include <QJsonValue>
#include <QSignalBlocker>
#include <QSet>
#include <algorithm>

namespace {
QString str(const QJsonValue &v) {
    return v.isNull() || v.isUndefined() ? QString() : v.toVariant().toString();
}
QString n(qint64 value) { return QString::number(value); }
qint64 num(const QJsonObject &row, const QString &key) { return row[key].toInteger(); }
QString field(const QJsonObject &row, const QString &key) { return str(row[key]); }
void diagnostic(QLabel *label, const QJsonObject &value, const QString &prefix = {}) {
    label->setText(prefix + value["label"].toString());
    label->setToolTip(value["tooltip"].toString());
    const auto kind = value["severity"].toString();
    label->setStyleSheet(kind == "error" ? "color:#c23b3b; font-weight:600;" :
                         kind == "warn" ? "color:#b36b00; font-weight:600;" :
                         kind == "ok" ? "color:#218c4f;" : "");
}
void cells(QTableWidget *table, const QStringList &values) {
    const auto row = table->rowCount();
    table->insertRow(row);
    for (int col = 0; col < values.size(); ++col) {
        auto *item = new QTableWidgetItem(values[col]);
        item->setFlags(item->flags() & ~Qt::ItemIsEditable);
        table->setItem(row, col, item);
    }
}
QString ranges(QList<qint64> values) {
    if (values.isEmpty()) return "—";
    std::sort(values.begin(), values.end());
    values.erase(std::unique(values.begin(), values.end()), values.end());
    QStringList result;
    qint64 start = values.front(), last = start;
    const auto push = [&] { result << ("#" + n(start) + (start == last ? QString() : "–" + n(last))); };
    for (auto value : values) {
        if (value == last) continue;
        if (value == last + 1) last = value;
        else { push(); start = last = value; }
    }
    push();
    return result.join(", ");
}
QString translation(const QJsonObject &row) {
    const auto state = field(row, "translation_status");
    const auto quality = field(row, "translation_quality_status");
    if (state == "translated") {
        if (quality == "accepted") return "Готова";
        if (quality == "rejected" || quality == "error") return "QC ошибка";
        return quality.isEmpty() ? "Переведена" : "Требует проверки";
    }
    if (state == "edited") return "Отредактирована";
    if (state == "stale") return "Устарела";
    if (state == "failed") return "Ошибка";
    return "—";
}
}

void ProjectCard::loadProject(const QJsonObject &value) {
    const auto summary = value["summary"].toObject();
    if (num(summary, "id") != project_ || num(summary, "account_id") != account_ ||
        !value["sources"].isArray() || !value["rulate"].isArray()) { fail(); return; }
    setWindowTitle(QString("Проект #%1 — %2").arg(project_).arg(field(summary, "title_ru")));
    id_->setText(n(project_));
    const auto url = field(summary, "rulate_url");
    url_->setText(url.isEmpty() ? "—" : url);
    count_->setText(n(num(summary, "rulate_chapter_count")));
    const auto login = field(summary, "account_login");
    const auto siteId = num(summary, "account_site_user_id");
    owner_->setText(login.isEmpty() ? "⚠ Непривязанный legacy-проект" :
                    login + (siteId ? " (Rulate ID " + n(siteId) + ")" : QString()));
    const auto sync = value["sync"].toObject();
    sync_->setText(QString("TOC: %1 | тексты: %2/%1").arg(num(sync, "total")).arg(num(sync, "synced")) +
                   (num(sync, "failed") ? " | ошибок: " + n(num(sync, "failed")) : QString()));
    const bool cover = !field(summary, "cover_url").trimmed().isEmpty();
    cover_->setText(cover ? "✅ Собрана" : "⚠ НЕ СОБРАНА — книга не участвует в рекламе");
    cover_->setStyleSheet(cover ? "" : "color:#b45309; font-weight:600;");
    lifecycleState_ = field(summary, "lifecycle_status");
    const QStringList states{"active","completed","archive"};
    lifecycle_->setCurrentIndex(states.indexOf(lifecycleState_));
    qualityOpenSource_=qualityOpenChapter_=0;
    sourceRows_ = value["sources"].toArray();
    rulateRows_ = value["rulate"].toArray();
    rulate_->setRowCount(0);
    diagnostic(numbering_, value["numbering"].toObject());
    glossary_->setSnapshot(value["glossary"].toObject());
    {
        const QSignalBlocker block(sources_);
        sources_->setRowCount(0);
        for (const auto &v : sourceRows_) {
            const auto row = v.toObject();
            if (num(row, "project_id") != project_) { fail(); return; }
            const bool found = num(row, "discovered_only") != 0;
            const auto extra = num(row, "last_new_chapters");
            const auto count = n(num(row, "toc_count")) + (extra > 0 ? " (+" + n(extra) + ")" : QString());
            cells(sources_, {field(row, "source_url"), found ? "—" : count, found ? "—" : "",
                             found ? "—" : n(num(row, "source_book_id")), field(row, "external_book_id")});
            if (!found) {
                auto *check = sources_->item(sources_->rowCount()-1, 2);
                check->setCheckState(num(row, "auto_check") ? Qt::Checked : Qt::Unchecked);
                check->setFlags(check->flags() & ~Qt::ItemIsUserCheckable);
            }
        }
        if (!sourceRows_.isEmpty()) {
            int row = 0;
            for (int i=0;i<sourceRows_.size();++i)
                if (refreshSource_>0 && num(sourceRows_[i].toObject(),"id") == refreshSource_) { row=i; break; }
            sources_->selectRow(row);
        }
        refreshSource_ = 0;
    }
    loaded_ = true;
    qualityPages_->setSummary(value["quality_summary"].toObject(),
                              value["glossary"].toObject()["rows"].toArray().size());
    cardLog_->record("success","Rulate","Карточка прочитана",
        QString("Источников: %1 · глав Rulate: %2").arg(sourceRows_.size()).arg(rulateRows_.size()));
    const auto numbering = value["numbering"].toObject();
    if (numbering["issue_count"].toInteger() > 0)
        cardLog_->record("warning","Rulate","Нумерация Rulate",
            numbering["label"].toString());
    status_->setText(dynamic_cast<Window*>(parentWidget()) &&
        dynamic_cast<Window*>(parentWidget())->fixtureWritable()
        ? "Локальные действия доступны"
        : "Режим чтения — изменения недоступны");
    renderRulate({});
    chooseSource();
}

void ProjectCard::chooseSource() {
    if (!loaded_ || failed_) return;
    sourceLoaded_ = false;
    updateControls();
    chapterRows_ = {};
    toc_->setRowCount(0);
    renderRulate({});
    const auto row = sources_->currentRow();
    if (qualityOpenSource_ && selectedSource()!=qualityOpenSource_)
        qualityOpenSource_=qualityOpenChapter_=0;
    if (row < 0 || row >= sourceRows_.size()) {
        quality_->setText("Проверка TOC: —");
        quality_->setStyleSheet("");
        quality_->setToolTip("");
        return;
    }
    const auto source = sourceRows_[row].toObject();
    const auto id = num(source, "id");
    if (id <= 0) {
        // Invalidate any result still in flight, even when the new row has no local ID.
        ++generation_;
        timeout_.stop();
        if (reader_) { reader_->kill(); reader_.clear(); }
        quality_->setText("Источник найден — оглавление ещё не собрано");
        quality_->setStyleSheet("");
        quality_->setToolTip("");
        sourceLoaded_ = true;
        updateSelection();
        return;
    }
    quality_->setText("Загрузка…");
    quality_->setStyleSheet("");
    quality_->setToolTip("");
    request(id);
}

void ProjectCard::loadSource(const QJsonObject &value) {
    if (!value["chapters"].isArray() || !value["links"].isArray()) { fail(); return; }
    const auto current = sources_->currentRow();
    if (current < 0 || current >= sourceRows_.size()) { fail(); return; }
    const auto source = sourceRows_[current].toObject();
    const bool prepared = field(source, "domain") == "file" &&
                          field(source, "external_book_id").startsWith("prepared-translations-project-");
    chapterRows_ = value["chapters"].toArray();
    const auto links = value["links"].toArray();
    QHash<qint64, QList<qint64>> linkedOrders;
    for (const auto &entry : links) {
        const auto link = entry.toObject();
        if (num(link, "rulate_toc_order") > 0)
            linkedOrders[num(link, "source_chapter_index")].append(num(link, "rulate_toc_order"));
    }
    for (const auto &entry : value["chapters"].toArray()) {
        const auto row = entry.toObject();
        if (num(row, "project_source_id") != num(source, "id")) { fail(); return; }
        const auto parse = field(row, "parse_status");
        const auto trans = field(row, "translation_status");
        const auto publish = field(row, "publish_status");
        QString saved = !field(row, "edited_at").isEmpty() ? "Отредактирована" :
                        parse == "saved" ? "Собрана" : parse == "fuul_toc" ? "Только TOC" : parse == "error" ? "Ошибка" : "—";
        QString pub = publish == "published" ? "Выложена" : publish == "failed" ? "Ошибка" :
                      publish == "publishing" ? "В работе" : publish == "stopped" ? "Остановлена" : "—";
        cells(toc_, {n(num(row, "chapter_index")), field(row, "chapter_title"), saved,
                     parse.isEmpty() ? "" : n(num(row, "working_text_len")), translation(row),
                     trans.isEmpty() ? "" : n(num(row, "translated_text_len")), pub, field(row, "chapter_url")});
        const int index = toc_->rowCount()-1;
        auto *number = toc_->item(index,0);
        auto *title = toc_->item(index,1);
        number->setTextAlignment(Qt::AlignCenter);
        const auto orders = linkedOrders.value(num(row, "chapter_index"));
        const auto linkTip = orders.isEmpty() ? QString() : "Связь с Rulate: " + ranges(orders);
        if (!orders.isEmpty()) {
            number->setForeground(QColor("#2f6fba"));
            title->setForeground(QColor("#2f6fba"));
            number->setToolTip(linkTip);
            title->setToolTip(linkTip);
        }
        const auto duplicate = field(row, "duplicate_title_issue");
        if (!duplicate.isEmpty()) {
            title->setForeground(QColor("#b27600"));
            title->setToolTip(duplicate + (linkTip.isEmpty() ? QString() : "\n" + linkTip));
        }
        if (parse == "saved" || parse == "error")
            toc_->item(index,2)->setForeground(QColor(parse == "error" ? "#c23b3b" : "#218c4f"));
        const auto qc = field(row, "translation_quality_status");
        auto *translated = toc_->item(index,4);
        if (trans == "failed" || qc == "rejected" || qc == "error")
            translated->setForeground(QColor("#c23b3b"));
        else if (trans == "stale" || (trans == "translated" && !qc.isEmpty() && qc != "accepted"))
            translated->setForeground(QColor("#b27600"));
        else if (trans == "translated" || trans == "edited")
            translated->setForeground(QColor("#218c4f"));
        if (publish == "published" || publish == "failed" || publish == "publishing" || publish == "stopped")
            toc_->item(index,6)->setForeground(QColor(publish == "published" ? "#218c4f" : publish == "failed" ? "#c23b3b" : "#b27600"));
    }
    diagnostic(quality_, value["quality"].toObject(), prepared ? "" : "Локальное оглавление · ");
    sourceLoaded_ = true;
    renderRulate(links);
    updateSelection();
    cardLog_->record("success","Источник","Оглавление прочитано",
        QString("Источник #%1 · сохранённых глав: %2").arg(num(source,"id")).arg(toc_->rowCount()));
    completeQualityNavigation();
}

void ProjectCard::renderRulate(const QJsonArray &links) {
    QHash<qint64,QList<qint64>> byChapter;
    for (const auto &entry : links) {
        const auto link = entry.toObject();
        if (num(link, "source_chapter_index") > 0)
            byChapter[num(link, "rulate_chapter_id")].append(num(link, "source_chapter_index"));
    }
    const bool rebuild = rulate_->rowCount() != rulateRows_.size();
    if (rebuild) rulate_->setRowCount(0);
    int index = 0;
    for (const auto &entry : rulateRows_) {
        const auto row = entry.toObject();
        const auto id = num(row, "rulate_chapter_id");
        const auto indexes = byChapter.value(id);
        const bool delayed = num(row, "is_delayed") != 0;
        const bool saved = num(row, "text_len") > 0;
        if (rebuild) {
            QString access = num(row, "is_paid") ? "Платная" : "Бесплатная";
            if (delayed) {
                const auto date = QDateTime::fromString(field(row, "scheduled_at"), Qt::ISODate);
                access = date.isValid() ? "Отложена · " + date.toString("dd.MM hh:mm") : "Отложена";
            }
            cells(rulate_, {n(row["chapter_number"].isNull() ? num(row, "toc_order") : num(row, "chapter_number")),
                            field(row, "chapter_title"), access, saved ? "Открыть" : "Не собрана",
                            ranges(indexes), field(row, "chapter_url")});
            auto *number = rulate_->item(index,0);
            auto *title = rulate_->item(index,1);
            auto *local = rulate_->item(index,3);
            number->setTextAlignment(Qt::AlignCenter);
            local->setTextAlignment(Qt::AlignCenter);
            const auto issue = field(row, "numbering_issue");
            const auto error = field(row, "sync_status") == "error";
            title->setForeground(QColor(!issue.isEmpty() || error ? "#c23b3b" : delayed ? "#b27600" : "#218c4f"));
            if (!issue.isEmpty()) {
                number->setForeground(QColor("#c23b3b"));
                number->setToolTip(issue);
                title->setToolTip(issue);
            }
            rulate_->item(index,2)->setForeground(QColor(delayed ? "#b27600" : "#218c4f"));
            if (saved) {
                auto font = local->font();
                font.setUnderline(true);
                local->setFont(font);
                local->setForeground(QColor("#2f6fba"));
                local->setToolTip("Открыть сохранённую локальную копию");
            } else if (error) {
                local->setForeground(QColor("#c23b3b"));
            }
        }
        auto *link = rulate_->item(index,4);
        link->setText(ranges(indexes));
        link->setForeground(indexes.isEmpty() ? QBrush() : QBrush(QColor("#2f6fba")));
        ++index;
    }
}

void ProjectCard::updateSelection() {
    const auto count = toc_->selectionModel()->selectedRows().size();
    selection_->setText(count ? QString("Выбрано глав: %1").arg(count) :
                        QString("Без выбора: сбор и перевод всех %1 глав").arg(toc_->rowCount()));
    updateControls();
}
