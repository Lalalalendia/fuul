#include "project_card.h"
#include <QColor>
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
    sync_->setText(QString("TOC: %1 | тексты: %2").arg(num(sync, "total")).arg(num(sync, "synced")));
    const bool cover = !field(summary, "cover_url").trimmed().isEmpty();
    cover_->setText(cover ? "✅ Собрана" : "⚠ НЕ СОБРАНА — книга не участвует в рекламе");
    cover_->setStyleSheet(cover ? "" : "color:#b45309; font-weight:600;");
    const auto state = field(summary, "lifecycle_status");
    lifecycle_->setCurrentIndex(state == "completed" ? 1 : state == "archive" ? 2 : 0);
    sourceRows_ = value["sources"].toArray();
    rulateRows_ = value["rulate"].toArray();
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
        if (!sourceRows_.isEmpty()) sources_->selectRow(0);
    }
    loaded_ = true;
    status_->setText("Режим чтения — действия не подключены");
    renderRulate({});
    chooseSource();
}

void ProjectCard::chooseSource() {
    if (!loaded_ || failed_) return;
    sourceLoaded_ = false;
    toc_->setRowCount(0);
    renderRulate({});
    const auto row = sources_->currentRow();
    if (row < 0 || row >= sourceRows_.size()) return;
    const auto source = sourceRows_[row].toObject();
    const auto id = num(source, "id");
    if (id <= 0) {
        // Invalidate any result still in flight, even when the new row has no local ID.
        ++generation_;
        timeout_.stop();
        if (reader_) { reader_->kill(); reader_.clear(); }
        quality_->setText("Источник найден — оглавление ещё не собрано");
        sourceLoaded_ = true;
        updateSelection();
        return;
    }
    quality_->setText("Загрузка…");
    request(id);
}

void ProjectCard::loadSource(const QJsonObject &value) {
    if (!value["chapters"].isArray() || !value["links"].isArray()) { fail(); return; }
    const auto current = sources_->currentRow();
    if (current < 0 || current >= sourceRows_.size()) { fail(); return; }
    const auto source = sourceRows_[current].toObject();
    const bool prepared = field(source, "domain") == "file" &&
                          field(source, "external_book_id").startsWith("prepared-translations-project-");
    for (const auto &entry : value["chapters"].toArray()) {
        const auto row = entry.toObject();
        if (num(row, "project_source_id") != num(source, "id")) { fail(); return; }
        const auto parse = field(row, "parse_status");
        const auto trans = field(row, "translation_status");
        const auto publish = field(row, "publish_status");
        QString saved = !field(row, "edited_at").isEmpty() ? "Отредактирована" :
                        parse == "saved" ? "Собрана" : parse == "error" ? "Ошибка" : "—";
        QString pub = publish == "published" ? "Выложена" : publish == "failed" ? "Ошибка" : "—";
        cells(toc_, {n(num(row, "chapter_index")), field(row, "chapter_title"), saved,
                     parse.isEmpty() ? "" : n(num(row, "working_text_len")), translation(row),
                     trans.isEmpty() ? "" : n(num(row, "translated_text_len")), pub, field(row, "chapter_url")});
        if (saved == "Собрана" || saved == "Отредактирована") toc_->item(toc_->rowCount()-1, 2)->setForeground(QColor("#218c4f"));
    }
    quality_->setText(prepared ? "Проверка TOC ещё не подключена" :
                       "Только сохранённые главы — внешнее оглавление ещё не подключено");
    sourceLoaded_ = true;
    renderRulate(value["links"].toArray());
    updateSelection();
}

void ProjectCard::renderRulate(const QJsonArray &links) {
    rulate_->setRowCount(0);
    for (const auto &entry : rulateRows_) {
        const auto row = entry.toObject();
        const auto id = num(row, "rulate_chapter_id");
        QList<qint64> indexes;
        for (const auto &item : links) {
            const auto link = item.toObject();
            if (num(link, "rulate_chapter_id") == id && num(link, "source_chapter_index") > 0)
                indexes.append(num(link, "source_chapter_index"));
        }
        const bool delayed = num(row, "is_delayed") != 0;
        QString access = num(row, "is_paid") ? "Платная" : "Бесплатная";
        if (delayed) {
            const auto date = QDateTime::fromString(field(row, "scheduled_at"), Qt::ISODate);
            access = date.isValid() ? "Отложена · " + date.toString("dd.MM hh:mm") : "Отложена";
        }
        const bool saved = num(row, "text_len") > 0;
        cells(rulate_, {n(row["chapter_number"].isNull() ? num(row, "toc_order") : num(row, "chapter_number")),
                        field(row, "chapter_title"), access, saved ? "Открыть" : "Не собрана",
                        ranges(indexes), field(row, "chapter_url")});
        auto *title = rulate_->item(rulate_->rowCount()-1, 1);
        title->setForeground(QColor(delayed ? "#b27600" : "#218c4f"));
        if (!indexes.isEmpty()) rulate_->item(rulate_->rowCount()-1, 4)->setForeground(QColor("#2f6fba"));
        if (saved) {
            auto *item = rulate_->item(rulate_->rowCount()-1, 3);
            item->setToolTip("Локальная копия существует; редактор ещё не подключён");
        }
    }
}

void ProjectCard::updateSelection() {
    const auto count = toc_->selectionModel()->selectedRows().size();
    selection_->setText(count ? QString("Выбрано глав: %1").arg(count) :
                        QString("Без выбора: сбор и перевод всех %1 глав").arg(toc_->rowCount()));
}
