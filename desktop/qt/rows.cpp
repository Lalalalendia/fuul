#include "window.h"
#include <QColor>
#include <QJsonArray>
#include <QItemSelectionModel>
#include <QSignalBlocker>

namespace {
QStandardItem *item(const QJsonValue &value, qint64 id, bool centered) {
    auto *cell = new QStandardItem;
    cell->setData(value.toVariant(), Qt::DisplayRole);
    cell->setData(id, Qt::UserRole);
    if (centered) {
        cell->setTextAlignment(Qt::AlignCenter);
    }
    return cell;
}

QString auth(const QJsonObject &account) {
    const auto state = account["auth_status"].toString();
    if (state.isEmpty() || state == "new") return "Не входили";
    if (state == "authorized") return "Вход был";
    if (state == "failed") return "Ошибка";
    return state;
}

QList<QStandardItem*> ownerRow(const QJsonObject &account) {
    const qint64 id = account["id"].toInteger();
    auto *login = item(account["login"], id, false);
    auto last = account["last_auth"].toString();
    if (last.isEmpty()) last = "—";
    login->setToolTip(QString("Rulate user ID: %1\nПоследний вход: %2\nСостояние сессии проверяется на сайте перед операцией.\nДвойной щелчок по логину открывает профиль Rulate.")
        .arg(account["site_user_id"].toInteger()).arg(last));
    auto *status = item(QJsonValue(auth(account)), id, true);
    status->setToolTip("Сохранённый результат предыдущего входа, а не проверка действующей сессии.");
    return {item(account["id"], id, true), login, item(account["project_count"], id, true), status};
}
}

void Window::setAccounts(const QJsonObject &value) {
    {
        const QSignalBlocker block(accounts_->selectionModel());
        accountModel_->removeRows(0, accountModel_->rowCount());
        for (const auto &account : value["accounts"].toArray()) {
            accountModel_->appendRow(ownerRow(account.toObject()));
        }
        const auto legacy = value["legacy"].toInteger();
        if (legacy > 0) {
            accountModel_->appendRow(ownerRow({{"id", 0}, {"login", "⚠ Непривязанные"},
                                               {"project_count", legacy}, {"auth_status", "legacy"}}));
        }
        if (accountModel_->rowCount() > 0) {
            int selected = 0;
            if (registryAccount_ > 0) {
                for (int row = 0; row < accountModel_->rowCount(); ++row)
                    if (accountModel_->index(row, 0).data(Qt::UserRole).toLongLong() == registryAccount_)
                        selected = row;
            }
            accounts_->selectRow(selected);
        }
        registryAccount_ = -1;
    }
    // The account model may be filled before the tab is visible.
    accounts_->resizeColumnToContents(3);
    choose();
}

void Window::setProjects(const QJsonObject &value) {
    if (value["error"].toBool()) {
        failure();
        return;
    }
    const QSignalBlocker block(projects_->selectionModel());
    projectModel_->removeRows(0, projectModel_->rowCount());
    projects_->setEnabled(!busy_);
    const auto rows = value["rows"].toArray();
    const auto selected = value["selected"].toArray();
    for (const auto &entry : rows) {
        const auto row = entry.toObject();
        const auto cells = row["cells"].toArray();
        const auto colors = row["colors"].toArray();
        const auto tooltips = row["tooltips"].toArray();
        if (cells.size() != 10 || colors.size() != 10 || tooltips.size() != 10) {
            failure();
            return;
        }
        const auto id = row["id"].toInteger();
        QList<QStandardItem*> values;
        for (int i = 0; i < cells.size(); ++i) {
            auto *cell = item(cells.at(i), id, i != 1);
            cell->setData(row["eligible"].toBool(), Qt::UserRole + 1);
            cell->setData(row["pinned"].toBool(), Qt::UserRole + 2);
            cell->setToolTip(tooltips.at(i).toString());
            QColor color(colors.at(i).toString());
            if (color.isValid()) cell->setBackground(color);
            if (i == 2 && row["missing_cover"].toBool()) cell->setForeground(QColor("#a65a00"));
            values.append(cell);
        }
        projectModel_->appendRow(values);
        if (selected.contains(QJsonValue(id))) {
            projects_->selectionModel()->select(projectModel_->index(projectModel_->rowCount() - 1, 0),
                QItemSelectionModel::Select | QItemSelectionModel::Rows);
        }
    }
    const auto owners = accounts_->selectionModel()->selectedRows(0);
    if (!owners.isEmpty() && !busy_) {
        const auto index = owners.front();
        context_->setText(index.data(Qt::UserRole).toLongLong() == 0
            ? "⚠ Непривязанные старые проекты"
            : "Проекты: " + accountModel_->index(index.row(), 1).data().toString());
    }
    updateCounters();
}

void Window::updateCounters() {
    updateRegistryActions();
    const auto selection = projects_->selectionModel()->selectedRows(0);
    int eligible = 0;
    for (const auto &index : selection) {
        if (index.data(Qt::UserRole + 1).toBool()) ++eligible;
    }
    buttons_.value("bulk_rulate_chapters_button")->setText(QString("Собрать главы (%1)").arg(eligible));
    buttons_.value("bulk_rulate_metadata_button")->setText(QString("Собрать жанры и теги (%1)").arg(eligible));
    buttons_.value("bulk_ads_button")->setText(QString("Реклама (%1)").arg(eligible));
    buttons_.value("delete_selected_projects_button")->setText(selection.size() > 1
        ? QString("🗑 Удалить (%1)").arg(selection.size()) : QString("🗑 Удалить"));
}
