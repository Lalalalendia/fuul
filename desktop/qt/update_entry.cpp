//! Explicit candidate-only entry in the existing settings button.
#include "window.h"
#include "../updater-qt/update_dialog.h"
#include <QAction>
#include <QMenu>

bool Window::configureUpdateEntry(const QString &backend) {
    auto *settings = buttons_.value("settings_button", nullptr);
    if (!settings || settings->menu() || backend.isEmpty() || fixtureMode_) return false;
    auto *menu = new QMenu(settings);
    auto *other = menu->addAction(tr("Остальные настройки ещё не перенесены"));
    other->setEnabled(false);
    auto *action = menu->addAction(tr("Обновление FUUL…"));
    action->setObjectName("openUpdater");
    connect(action, &QAction::triggered, this, [this, backend] {
        // The modal dialog owns only the separate updater bridge. The
        // main reader and database stay untouched; no install action.
        for (auto *existing : findChildren<QDialog *>("fuulUpdateDialog", Qt::FindDirectChildrenOnly)) {
            if (existing->isVisible()) {
                existing->raise();
                existing->activateWindow();
                return;
            }
        }
        auto *dialog = new UpdateDialog(backend, this);
        dialog->setObjectName("fuulUpdateDialog");
        dialog->setAttribute(Qt::WA_DeleteOnClose);
        dialog->open();
    });
    settings->setMenu(menu);
    settings->setEnabled(true);
    settings->setToolTip(tr("Настройки — обновление FUUL (испытательный режим)"));
    return true;
}
