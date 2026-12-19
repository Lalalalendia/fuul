#include "live_translation_settings.h"
#include <QCheckBox>
#include <QComboBox>
#include <QDialog>
#include <QDialogButtonBox>
#include <QDoubleSpinBox>
#include <QFile>
#include <QFormLayout>
#include <QJsonDocument>
#include <QJsonArray>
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

void fillKeys(QComboBox &keys,const QJsonArray &rows,const QString &model,const QString &selected) {
    keys.clear();
    for (const auto &entry:rows) {
        const auto row=entry.toObject();
        const auto hash=row["key_sha256"].toString();
        const auto budget=row["models"].toObject()[model].toObject();
        if (hash.size()!=64 || budget.isEmpty()) continue;
        const auto remaining=budget["remaining"];
        const auto quota=remaining.isDouble()?QString::number(remaining.toInteger()):"не определён";
        const auto auth=row["auth"].toString()=="rejected"?"отклонён":
            row["auth"].toString()=="verified"?"проверен":"не проверен";
        const bool eligible=budget["eligible"].toBool();
        keys.addItem(QString("%1 · %2 · локальный остаток: %3%4")
            .arg(hash.right(8),auth,quota,eligible?"":" · недоступен"),hash);
        keys.setItemData(keys.count()-1,eligible,Qt::UserRole+1);
    }
    keys.setCurrentIndex(keys.findData(selected));
}
}

bool editLiveTranslationSettings(const QJsonObject &original,QJsonObject &draft,QWidget *parent) {
    QDialog dialog(parent);
    dialog.setObjectName("live_translation_settings");
    dialog.setWindowTitle("Настройки испытательного перевода Gemini");
    dialog.resize(640,480);
    auto *layout=new QFormLayout(&dialog);
    auto *note=new QLabel("Настройки действуют только для выбранной главы. "
        "Квоты оценены по локальной истории, не по данным сервера. "
        "Сохранённые ключи, глоссарий и исходный профиль не изменяются.");
    note->setWordWrap(true);
    layout->addRow(note);
    auto *models=new QComboBox;
    models->setObjectName("live_settings_model");
    layout->addRow("Модель",models);
    if (!fillModels(*models,original["model_id"].toString())) return false;
    auto *keys=new QComboBox;
    keys->setObjectName("live_settings_key");
    layout->addRow("Сохранённый ключ",keys);
    const auto rows=original["key_review"].toArray();
    fillKeys(*keys,rows,models->currentData().toString(),original["key_sha256"].toString());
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
            && text.toUtf8().size()<=32768 && keys->currentData(Qt::UserRole+1).toBool());
    };
    QObject::connect(keys,&QComboBox::currentIndexChanged,&dialog,validate);
    QObject::connect(models,&QComboBox::currentIndexChanged,&dialog,[&]{
        const auto selected=keys->currentData().toString();
        fillKeys(*keys,rows,models->currentData().toString(),selected);
        validate();
    });
    QObject::connect(prompt,&QPlainTextEdit::textChanged,&dialog,validate);
    QObject::connect(buttons,&QDialogButtonBox::accepted,&dialog,&QDialog::accept);
    QObject::connect(buttons,&QDialogButtonBox::rejected,&dialog,&QDialog::reject);
    validate();
    if (dialog.exec()!=QDialog::Accepted) return false;
    request["stream"]=stream->isChecked();
    if (overrideTemperature->isChecked()) request["temperature_override"]=temperature->value();
    else request.remove("temperature_override");
    draft=QJsonObject{{"model_id",models->currentData().toString()},{"request",request},
                      {"key_sha256",keys->currentData().toString()},
                      {"custom_prompt",prompt->toPlainText()}};
    return true;
}
