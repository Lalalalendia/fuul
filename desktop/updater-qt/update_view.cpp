#include "update_dialog.h"
#include <QHBoxLayout>
#include <QLabel>
#include <QProgressBar>
#include <QPushButton>
#include <QVBoxLayout>

void UpdateDialog::buildView() {
    setWindowTitle(tr("Обновление FUUL"));
    setMinimumWidth(460);
    auto *layout = new QVBoxLayout(this);
    version_ = new QLabel(this);
    status_ = new QLabel(this);
    status_->setObjectName("updateStatus");
    details_ = new QLabel(this);
    details_->setObjectName("updateDetails");
    for (auto *label : {version_, status_, details_}) {
        label->setTextFormat(Qt::PlainText);
        label->setWordWrap(true);
        layout->addWidget(label);
    }
    progress_ = new QProgressBar(this);
    progress_->setObjectName("updateProgress");
    progress_->setRange(0, 100);
    layout->addWidget(progress_);

    auto *actions = new QHBoxLayout;
    auto button = [this, actions](const QString &text, const char *name) {
        auto *result = new QPushButton(text, this);
        result->setObjectName(QString::fromLatin1(name));
        actions->addWidget(result);
        return result;
    };
    check_ = button(tr("Проверить"), "updateCheck");
    download_ = button(tr("Скачать"), "updateDownload");
    cancel_ = button(tr("Отменить"), "updateCancel");
    discard_ = button(tr("Сбросить"), "updateDiscard");
    layout->addLayout(actions);
    auto *footer = new QHBoxLayout;
    install_ = new QPushButton(tr("Установить при перезапуске"), this);
    install_->setObjectName("updateInstall");
    close_ = new QPushButton(tr("Закрыть"), this);
    close_->setObjectName("updateClose");
    footer->addWidget(install_);
    footer->addStretch();
    footer->addWidget(close_);
    layout->addLayout(footer);
    connect(check_, &QPushButton::clicked, this, [this] { send("check"); });
    connect(download_, &QPushButton::clicked, this, [this] { send("download"); });
    connect(cancel_, &QPushButton::clicked, this, [this] { send("cancel"); });
    connect(discard_, &QPushButton::clicked, this, [this] { send("discard"); });
    connect(install_, &QPushButton::clicked, this, [this] { send("prepare_restart"); });
    connect(close_, &QPushButton::clicked, this, [this] { close(); });
    render();
}

void UpdateDialog::render() {
    version_->setText(tr("Текущая версия: %1").arg(current_.isEmpty() ? tr("—") : current_));
    QString label;
    if (closing_) label = tr("Завершение работы модуля обновления…");
    else if (state_ == "connecting") label = tr("Подключение к модулю обновления…");
    else if (state_ == "disconnected") label = tr("Модуль обновления недоступен.");
    else if (waitingOp_ == "prepare_restart") label = tr("Подготовка проверенной версии…");
    else if (!channelReady_) label = tr("Канал обновлений пока не настроен: требуется постоянная подпись издателя и выпуск стабильной версии.");
    else if (state_ == "checking") label = tr("Проверка обновлений…");
    else if (state_ == "latest") label = tr("Установлена последняя версия.");
    else if (state_ == "available") label = tr("Доступна версия %1.").arg(offered_);
    else if (state_ == "downloading") label = tr("Загрузка версии %1…").arg(offered_);
    else if (state_ == "cancelling") label = tr("Отмена операции…");
    else if (state_ == "cancelled") label = tr("Операция отменена.");
    else if (state_ == "ready") label = tr("Пакет версии %1 проверен.").arg(offered_);
    else if (state_ == "package_claimed") label = error_.isEmpty()
        ? tr("Версия %1 подготовлена. Будет проверена и открыта при следующем запуске.").arg(offered_)
        : tr("Не удалось подготовить обновление.");
    else if (state_ == "failed") label = tr("Ошибка обновления.");
    else label = tr("Проверка обновлений ещё не выполнялась.");
    status_->setText(label);

    QString details = error_;
    if (details.startsWith("HOLD: FUUL publisher key not provisioned"))
        details = tr("HOLD: ключ издателя FUUL ещё не настроен.");
    if (total_ > 0) {
        const auto size = tr("%1 / %2 байт").arg(done_).arg(total_);
        details = details.isEmpty() ? size : details + '\n' + size;
    }
    if (details.isEmpty()) details = installSupported_
        ? tr("Новая версия устанавливается отдельно. Работающая программа и библиотека не заменяются.")
        : tr("Установка недоступна: канал издателя или расположение программы не готовы.");
    details_->setText(details);
    progress_->setVisible(waitingOp_ == "prepare_restart" || state_ == "checking"
                          || state_ == "downloading" || state_ == "cancelling");
    if (state_ == "downloading" && total_ > 0) {
        progress_->setRange(0, 100);
        progress_->setValue(static_cast<int>(done_ * 100 / total_));
    } else {
        progress_->setRange(0, 0);
    }

    const bool available = ready_ && !failed_ && !closing_ && !waitingId_;
    check_->setEnabled(available && (state_ == "idle" || state_ == "latest" || state_ == "failed" || state_ == "cancelled"));
    download_->setEnabled(available && channelReady_ && state_ == "available");
    cancel_->setEnabled(available && (state_ == "checking" || state_ == "downloading"));
    discard_->setEnabled(available && (state_ == "available" || state_ == "ready"));
    install_->setEnabled(available && channelReady_ && installSupported_ && state_=="ready");
    close_->setEnabled(!closing_);
}
