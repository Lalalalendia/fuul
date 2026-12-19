//! The real workspace and the reference GUI share the same updater bridge.
//! A startup check never grants install authority or bypasses publisher trust.
#include "window.h"
#include "../updater-qt/update_dialog.h"
#include <QAction>
#include <QFileInfo>
#include <QMenu>

namespace {
void openUpdater(Window *window, const QString &backend, bool automatic) {
    for (auto *child : window->findChildren<QDialog *>("fuulUpdateDialog", Qt::FindDirectChildrenOnly)) {
        auto *existing = dynamic_cast<UpdateDialog *>(child);
        if (!existing || existing->closing()) continue;
        if (!automatic) existing->openManually();
        return;
    }
    auto *dialog = new UpdateDialog(backend, window, automatic);
    dialog->setObjectName("fuulUpdateDialog");
    dialog->setAttribute(Qt::WA_DeleteOnClose);
    if (!automatic) dialog->openManually();
}
}

bool Window::configureUpdateEntry(const QString &backend) {
    auto *settings = buttons_.value("settings_button", nullptr);
    if (!settings || settings->menu() || backend.isEmpty() || fixtureMode_) return false;
    auto *menu = new QMenu(settings);
    auto *other = menu->addAction(tr("Остальные настройки ещё не перенесены"));
    other->setEnabled(false);
    auto *action = menu->addAction(tr("Обновление FUUL…"));
    action->setObjectName("openUpdater");
    connect(action, &QAction::triggered, this, [this, backend] {
        openUpdater(this, backend, false);
    });
    settings->setMenu(menu);
    settings->setEnabled(true);
    settings->setToolTip(tr("Настройки — обновление FUUL (испытательный режим)"));
    return true;
}

bool Window::configureOrdinaryUpdates(const QString &backend) {
    auto *button = buttons_.value("update_button", nullptr);
    const QFileInfo program(backend);
    if (!button || fixtureMode_ || !managedProfile_ || !workspaceRegistry_
        || !program.isAbsolute() || !program.isFile() || program.isSymLink()) return false;
    button->show();
    button->setEnabled(true);
    button->setToolTip(tr("Обновление FUUL: проверка при запуске и проверка вручную"));
    const auto path = program.canonicalFilePath();
    connect(button, &QPushButton::clicked, this, [this, path] {
        openUpdater(this, path, false);
    });
    QTimer::singleShot(750, this, [this, path] {
        if (isVisible() && !draining_ && !readerClosing_)
            openUpdater(this, path, true);
    });
    return true;
}
