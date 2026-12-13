#include "live_translation_settings.h"
#include <QCheckBox>
#include <QComboBox>
#include <QDialog>
#include <QDialogButtonBox>
#include <QDoubleSpinBox>
#include <QFile>
#include <QFormLayout>
#include <QJsonDocument>
#include <QLabel>
#include <QPlainTextEdit>
#include <QPushButton>

namespace {
bool fillModels(QComboBox &models,const QString &selected) {
    QFile file(":/fuul/api_providers.json");
    if (!file.open(QIODevice::ReadOnly)) return false;
    const auto catalogue=QJsonDocument::fromJson(file.readAll()).object();
    const auto entries=catalogue["gemini"].toObject()["models"].toObject();
    for (auto it=entries.constBegin();it!=entries.constEnd();++it) {
        const auto model=it.value().toObject();
        const auto id=model["id"].toString();
        if (!id.isEmpty() && !model["legacy_model"].toBool()) models.addItem(it.key(),id);
    }
    const auto index=models.findData(selected);
    if (index<0) return false;
    models.setCurrentIndex(index);
    return true;
}
}

bool editLiveTranslationSettings(const QJsonObject &original,QJsonObject &draft,QWidget *parent) {
    QDialog dialog(parent);
    dialog.setObjectName("live_translation_settings");
    dialog.setWindowTitle("Настройки испытательного перевода Gemini");
    dialog.resize(640,480);
    auto *layout=new QFormLayout(&dialog);
    auto *note=new QLabel("Настройки действуют только для выбранной главы. "
        "Сохранённый ключ, глоссарий и исходный профиль не изменяются.");
    note->setWordWrap(true);
    layout->addRow(note);
    auto *models=new QComboBox;
    models->setObjectName("live_settings_model");
    layout->addRow("Модель",models);
    if (!fillModels(*models,original["model_id"].toString())) return false;
    auto request=original["request"].toObject();
    auto *stream=new QCheckBox("Потоковый ответ");
    stream->setChecked(request["stream"].toBool());
    layout->addRow(stream);
    auto *overrideTemperature=new QCheckBox("Переопределить температуру (если модель поддерживает)");
    overrideTemperature->setChecked(request["temperature_override"].isDouble());
    layout->addRow(overrideTemperature);
    auto *temperature=new QDoubleSpinBox;
    temperature->setRange(0.0,2.0);
    temperature->setDecimals(2);
    temperature->setSingleStep(0.05);
    temperature->setValue(request["temperature_override"].toDouble(request["temperature"].toDouble(0.2)));
    temperature->setEnabled(overrideTemperature->isChecked());
    QObject::connect(overrideTemperature,&QCheckBox::toggled,temperature,&QDoubleSpinBox::setEnabled);
    layout->addRow("Температура",temperature);
    auto *prompt=new QPlainTextEdit(original["custom_prompt"].toString());
    prompt->setObjectName("live_settings_prompt");
    layout->addRow("Промпт",prompt);
    auto *buttons=new QDialogButtonBox(QDialogButtonBox::Ok|QDialogButtonBox::Cancel);
    buttons->setObjectName("live_settings_buttons");
    layout->addRow(buttons);
    const auto validate=[&]{
        const auto text=prompt->toPlainText();
        buttons->button(QDialogButtonBox::Ok)->setEnabled(!text.trimmed().isEmpty()
            && text.toUtf8().size()<=32768);
    };
    QObject::connect(prompt,&QPlainTextEdit::textChanged,&dialog,validate);
    QObject::connect(buttons,&QDialogButtonBox::accepted,&dialog,&QDialog::accept);
    QObject::connect(buttons,&QDialogButtonBox::rejected,&dialog,&QDialog::reject);
    validate();
    if (dialog.exec()!=QDialog::Accepted) return false;
    request["stream"]=stream->isChecked();
    if (overrideTemperature->isChecked()) request["temperature_override"]=temperature->value();
    else request.remove("temperature_override");
    draft=QJsonObject{{"model_id",models->currentData().toString()},{"request",request},
                      {"custom_prompt",prompt->toPlainText()}};
    return true;
}
